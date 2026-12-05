from __future__ import annotations
from app.db import db
from app.services.common import now, row, rows


def overview(project_id: int = 1) -> dict:
    with db() as conn:
        p = row(conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
        pol = row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())
        depth = conn.execute(
            "SELECT COUNT(*) AS c FROM cache_entries WHERE project_id=? AND state='有效'",
            (project_id,),
        ).fetchone()["c"]
        size = conn.execute(
            "SELECT COALESCE(SUM(size_kb),0) AS s FROM cache_entries WHERE project_id=? AND state='有效'",
            (project_id,),
        ).fetchone()["s"]
        return {"工程": p, "策钉": pol, "有效条数": depth, "占用KB": size}


def list_projects() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM projects ORDER BY id").fetchall())


def list_modules(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM modules WHERE project_id=? ORDER BY id", (project_id,)
            ).fetchall()
        )


def list_changes(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM changes WHERE project_id=? ORDER BY id DESC LIMIT 40",
                (project_id,),
            ).fetchall()
        )


def add_change(project_id: int, path: str, digest: str) -> dict:
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO changes(project_id, path, digest, state, at) VALUES (?,?,?,?,?)",
            (project_id, path, digest, "待编", now()),
        )
        cid = cur.lastrowid
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
            (project_id, "变更", f"{path}:{digest}", now()),
        )
        return row(conn.execute("SELECT * FROM changes WHERE id=?", (cid,)).fetchone())


def list_jobs(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM jobs WHERE project_id=? ORDER BY id DESC LIMIT 40",
                (project_id,),
            ).fetchall()
        )


def list_cache(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM cache_entries WHERE project_id=? ORDER BY id",
                (project_id,),
            ).fetchall()
        )


def list_artifacts(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM artifacts WHERE project_id=? ORDER BY id DESC LIMIT 40",
                (project_id,),
            ).fetchall()
        )


def get_policy() -> dict:
    with db() as conn:
        return row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())


def set_policy(**kwargs) -> dict:
    allowed = {"max_entries", "ttl_min", "auto_invalidate", "freeze", "fail_close"}
    fields = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if "fail_close" in fields and fields["fail_close"] not in ("待编续命", "改失败"):
        return {"结果": "失败", "说明": "失败收口听法只接受 待编续命 / 改失败"}
    if not fields:
        return get_policy()
    sets = ", ".join(f"{k}=?" for k in fields)
    with db() as conn:
        conn.execute(f"UPDATE policy SET {sets} WHERE id=1", tuple(fields.values()))
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (1, '策钉', ?, ?)",
            (str(fields), now()),
        )
        return row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())


def decide_hit(project_id: int, key_digest: str, force_miss: bool = False,
               change_digest: str | None = None) -> dict:
    with db() as conn:
        pol = row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())
        if pol.get("freeze") == "是":
            return {"结果": "冻结拒裁", "命中": "否", "说明": "策钉冻结中"}
        change = None
        if change_digest:
            change = row(
                conn.execute(
                    "SELECT * FROM changes WHERE project_id=? AND digest=? ORDER BY id DESC LIMIT 1",
                    (project_id, change_digest),
                ).fetchone()
            )
            if change and change.get("state") == "失败":
                # 改失败档下没有显式重开迹，二次入编必须拒绝，不得静默开编
                cur = conn.execute(
                    "INSERT INTO jobs(project_id, change_id, kind, state, cache_hit, at) VALUES (?,?,?,?,?,?)",
                    (project_id, change["id"], "命中判", "失败", "否", now()),
                )
                conn.execute(
                    "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
                    (
                        project_id,
                        "拒编",
                        f"变更{change['id']}已失败且无重开迹，拒绝开编 {key_digest}",
                        now(),
                    ),
                )
                return {
                    "结果": "拒绝",
                    "命中": "否",
                    "任务ID": cur.lastrowid,
                    "说明": "变更处于失败态，未显式重开，禁止入编",
                }
        ent = row(
            conn.execute(
                "SELECT * FROM cache_entries WHERE project_id=? AND key_digest=? AND state='有效'",
                (project_id, key_digest),
            ).fetchone()
        )
        hit = bool(ent) and not force_miss
        cur = conn.execute(
            "INSERT INTO jobs(project_id, change_id, kind, state, cache_hit, at) VALUES (?,?,?,?,?,?)",
            (
                project_id,
                change["id"] if change else None,
                "命中判",
                "完成",
                "是" if hit else "否",
                now(),
            ),
        )
        jid = cur.lastrowid
        if hit:
            conn.execute(
                "UPDATE cache_entries SET hits=hits+1 WHERE id=?", (ent["id"],)
            )
            detail = f"命中 {key_digest}"
        else:
            fp = f"fp-{key_digest[-4:]}-{jid}"
            size = 100 + (jid % 50)
            depth = conn.execute(
                "SELECT COUNT(*) AS c FROM cache_entries WHERE project_id=? AND state='有效'",
                (project_id,),
            ).fetchone()["c"]
            if depth >= int(pol["max_entries"]):
                oldest = conn.execute(
                    "SELECT id FROM cache_entries WHERE project_id=? AND state='有效' ORDER BY id LIMIT 1",
                    (project_id,),
                ).fetchone()
                if oldest:
                    conn.execute(
                        "UPDATE cache_entries SET state='驱逐' WHERE id=?", (oldest["id"],)
                    )
            conn.execute(
                "INSERT INTO cache_entries(project_id, key_digest, artifact_fp, size_kb, hits, state, at) VALUES (?,?,?,?,0,'有效',?)",
                (project_id, key_digest, fp, size, now()),
            )
            conn.execute(
                "INSERT INTO artifacts(project_id, job_id, name, fingerprint, size_kb, at) VALUES (?,?,?,?,?,?)",
                (project_id, jid, f"out-{jid}.o", fp, size, now()),
            )
            detail = f"未命中落缓存 {key_digest}"
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
            (project_id, "命中判", detail, now()),
        )
        return {
            "结果": "完成",
            "命中": "是" if hit else "否",
            "任务ID": jid,
            "说明": detail,
        }


def inject_failure(project_id: int, key_digest: str, change_digest: str | None = None,
                   point: str = "落格前") -> dict:
    """失败收口：夹具把一次未命中编译任务打成失败。

    point=纹后 时先写半截缓存格/产物纹再回滚，验证失败当拍不得残留有效新格。
    变更行去向只听策钉页 fail_close：待编续命保持待编，改失败置失败。
    """
    with db() as conn:
        pol = row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())
        fail_close = pol.get("fail_close") or "待编续命"
        change = None
        if change_digest:
            change = row(
                conn.execute(
                    "SELECT * FROM changes WHERE project_id=? AND digest=? ORDER BY id DESC LIMIT 1",
                    (project_id, change_digest),
                ).fetchone()
            )
        cur = conn.execute(
            "INSERT INTO jobs(project_id, change_id, kind, state, cache_hit, at) VALUES (?,?,?,?,?,?)",
            (
                project_id,
                change["id"] if change else None,
                "失败注",
                "失败",
                "否",
                now(),
            ),
        )
        jid = cur.lastrowid
        rolled_back = False
        if point == "纹后":
            # 注入点落在产物纹已写之后：先落半截格与纹，再回滚，不留有效新格
            fp = f"fp-half-{jid}"
            conn.execute(
                "INSERT INTO cache_entries(project_id, key_digest, artifact_fp, size_kb, hits, state, at) VALUES (?,?,?,?,0,'有效',?)",
                (project_id, key_digest, fp, 77, now()),
            )
            conn.execute(
                "INSERT INTO artifacts(project_id, job_id, name, fingerprint, size_kb, at) VALUES (?,?,?,?,?,?)",
                (project_id, jid, f"half-{jid}.o", fp, 77, now()),
            )
            conn.execute(
                "DELETE FROM cache_entries WHERE project_id=? AND key_digest=? AND state='有效' AND artifact_fp=?",
                (project_id, key_digest, fp),
            )
            conn.execute(
                "DELETE FROM artifacts WHERE job_id=? AND fingerprint=?",
                (jid, fp),
            )
            rolled_back = True
        change_state = None
        if change:
            change_state = "待编" if fail_close == "待编续命" else "失败"
            conn.execute(
                "UPDATE changes SET state=? WHERE id=? AND project_id=?",
                (change_state, change["id"], project_id),
            )
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
            (
                project_id,
                "失败收口",
                f"任务{jid}失败 注入点={point} 回滚={rolled_back} 听法={fail_close} 变更态={change_state or '无'}",
                now(),
            ),
        )
        return {
            "结果": "失败",
            "任务ID": jid,
            "注入点": point,
            "回滚": rolled_back,
            "听法": fail_close,
            "变更态": change_state,
            "说明": "编译队任务已打成失败，半截格已回滚" if rolled_back else "编译队任务已打成失败",
        }


def reopen_change(project_id: int, change_id: int) -> dict:
    """显式重开迹：只有失败态变更可重开，重开后回到待编并留台账。"""
    with db() as conn:
        change = row(
            conn.execute(
                "SELECT * FROM changes WHERE id=? AND project_id=?",
                (change_id, project_id),
            ).fetchone()
        )
        if not change:
            return {"结果": "失败", "说明": "无此变更"}
        if change["state"] != "失败":
            return {"结果": "失败", "说明": f"变更态为{change['state']}，仅失败态可重开"}
        conn.execute(
            "UPDATE changes SET state='待编', reopen_count=reopen_count+1 WHERE id=? AND project_id=?",
            (change_id, project_id),
        )
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
            (project_id, "重开", f"变更{change_id}显式重开，失败态回到待编", now()),
        )
        return row(
            conn.execute("SELECT * FROM changes WHERE id=?", (change_id,)).fetchone()
        )


def invalidate(project_id: int, entry_id: int | None = None, key_digest: str | None = None) -> dict:
    with db() as conn:
        if entry_id:
            conn.execute(
                "UPDATE cache_entries SET state='作废' WHERE id=? AND project_id=?",
                (entry_id, project_id),
            )
            target = f"id={entry_id}"
        elif key_digest:
            conn.execute(
                "UPDATE cache_entries SET state='作废' WHERE key_digest=? AND project_id=? AND state='有效'",
                (key_digest, project_id),
            )
            target = key_digest
        else:
            return {"结果": "失败", "说明": "缺目标"}
        conn.execute(
            "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
            (project_id, "作废", target, now()),
        )
        return {"结果": "完成", "目标": target}


def start_half(project_id: int, target: str) -> dict:
    with db() as conn:
        pol = row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())
        snap = f"max={pol['max_entries']};ttl={pol['ttl_min']}"
        cur = conn.execute(
            "INSERT INTO inflight(project_id, kind, target, state, policy_snap, at) VALUES (?,?,?,?,?,?)",
            (project_id, "半编", target, "进行中", snap, now()),
        )
        return {"结果": "已起", "半编ID": cur.lastrowid, "策钉快照": snap}


def finish_half(half_id: int, success: bool = True) -> dict:
    with db() as conn:
        h = row(conn.execute("SELECT * FROM inflight WHERE id=?", (half_id,)).fetchone())
        if not h or h["state"] != "进行中":
            return {"结果": "失败", "说明": "无进行中半编"}
        state = "成功" if success else "失败"
        conn.execute("UPDATE inflight SET state=? WHERE id=?", (state, half_id))
        if not success:
            conn.execute(
                "INSERT INTO events(project_id, kind, detail, at) VALUES (?,?,?,?)",
                (h["project_id"], "半编失败", h["target"], now()),
            )
            return {"结果": "完成", "半编态": state}
        project_id = h["project_id"]
        target = h["target"]
    decide = decide_hit(project_id, target, force_miss=True)
    return {"结果": "完成", "半编态": state, "收口": decide}


def list_inflight(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM inflight WHERE project_id=? ORDER BY id DESC LIMIT 20",
                (project_id,),
            ).fetchall()
        )


def list_events(project_id: int) -> list[dict]:
    with db() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM events WHERE project_id=? ORDER BY id DESC LIMIT 50",
                (project_id,),
            ).fetchall()
        )


def get_verify(project_id: int) -> dict:
    with db() as conn:
        proj = row(
            conn.execute(
                "SELECT * FROM verify_proj WHERE project_id=? ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        )
        depth = conn.execute(
            "SELECT COUNT(*) AS c FROM cache_entries WHERE project_id=? AND state='有效'",
            (project_id,),
        ).fetchone()["c"]
        pol = row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())
        measured = f"有效{depth}条/上限{pol['max_entries']}"
        return {"投影": proj, "实测": measured, "深度": depth, "上限": pol["max_entries"]}


def set_verify(project_id: int, projection: str) -> dict:
    with db() as conn:
        conn.execute(
            "INSERT INTO verify_proj(project_id, kind, projection, at) VALUES (?,?,?,?)",
            (project_id, "缓存深度", projection, now()),
        )
        return get_verify(project_id)


def fingerprint_check(project_id: int, fingerprint: str) -> dict:
    with db() as conn:
        art = row(
            conn.execute(
                "SELECT * FROM artifacts WHERE project_id=? AND fingerprint=?",
                (project_id, fingerprint),
            ).fetchone()
        )
        cache = row(
            conn.execute(
                "SELECT * FROM cache_entries WHERE project_id=? AND artifact_fp=?",
                (project_id, fingerprint),
            ).fetchone()
        )
        ok = bool(art) and bool(cache) and cache.get("state") == "有效"
        return {
            "结果": "一致" if ok else "不一致",
            "产物": art,
            "缓存格": cache,
        }
