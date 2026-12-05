"""失败收口听法核对：待编续命 / 改失败 两档及全部旁路。

只通过 HTTP API 核对页面看得见的态，不手改库冒充；
对照屏不参与变更态裁决，半编途不替代变更态。
"""
from __future__ import annotations

import os
import pathlib
import sqlite3
import tempfile
import unittest

_tmp = tempfile.mkdtemp(prefix="failclose-")
_DB = pathlib.Path(_tmp) / "t.db"
os.environ["BUILDCACHE_DB"] = str(_DB)

from contextlib import contextmanager  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402
from app.main import app  # noqa: E402
from app.db import init_schema, migrate  # noqa: E402
from app import seed as seedmod  # noqa: E402
from app.seed import reset_database  # noqa: E402
from app.services import build  # noqa: E402

# overlay 文件系统上每次提交 fsync 很慢；测试改用纯内存连接，不触碰生产配置
_MEM_CONN = sqlite3.connect("file:failclose-tests?mode=memory&cache=shared",
                            uri=True, check_same_thread=False)
_MEM_CONN.row_factory = sqlite3.Row
_MEM_CONN.execute("PRAGMA foreign_keys=ON")
_MEM_CONN.execute("PRAGMA journal_mode=MEMORY")
_MEM_CONN.execute("PRAGMA synchronous=OFF")


@contextmanager
def _mem_db():
    # 共享内存连接不能随请求关闭，提交/回滚但保留连接
    try:
        yield _MEM_CONN
        _MEM_CONN.commit()
    except Exception:
        _MEM_CONN.rollback()
        raise


dbmod.connect = lambda: _MEM_CONN
dbmod.db = _mem_db
# 业务模块用 from app.db import db 直接绑定，需同步替换
seedmod.db = _mem_db
build.db = _mem_db
init_schema(_MEM_CONN)

API = "/api"


class FailCloseBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cm = TestClient(app)
        cls.c = cls._cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        reset_database()

    # -- 抄态助手：二次再裁之前先抄变更态/任务态/缓存条数 --
    def snapshot(self, pid=1, key=None):
        changes = self.c.get(f"{API}/变更加?工程ID={pid}").json()["列表"]
        jobs = self.c.get(f"{API}/编译队?工程ID={pid}").json()["列表"]
        cache = self.c.get(f"{API}/缓存格?工程ID={pid}").json()["列表"]
        valid = [x for x in cache if x["state"] == "有效"]
        return {
            "changes": changes,
            "jobs": jobs,
            "valid_count": len(valid),
            "key_valid": [x for x in valid if not key or x["key_digest"] == key],
        }

    def set_mode(self, mode):
        r = self.c.post(f"{API}/策钉页", json={"失败收口": mode})
        self.assertEqual(r.json()["fail_close"], mode)

    def add_change(self, digest, pid=1, path="src/spike.c"):
        return self.c.post(
            f"{API}/变更加", json={"工程ID": pid, "路径": path, "摘要": digest}
        ).json()

    def inject(self, digest, point="落格前", pid=1, key=None):
        return self.c.post(
            f"{API}/失败注",
            json={
                "工程ID": pid,
                "键摘要": key or digest,
                "变更摘要": digest,
                "注入点": point,
            },
        ).json()

    def change_row(self, digest, pid=1):
        rows = self.c.get(f"{API}/变更加?工程ID={pid}").json()["列表"]
        hits = [x for x in rows if x["digest"] == digest]
        return hits[0] if hits else None

    def latest_job(self, pid=1):
        return self.c.get(f"{API}/编译队?工程ID={pid}").json()["列表"][0]

    def latest_event(self, pid=1):
        return self.c.get(f"{API}/台账读?工程ID={pid}").json()["列表"][0]


class Test待编续命档(FailCloseBase):
    def test_失败后保持待编且允许二次未命中开编(self):
        self.set_mode("待编续命")
        self.add_change("chg-fail-spike")
        before = self.snapshot(key="chg-fail-spike")

        r = self.inject("chg-fail-spike", point="落格前")
        self.assertEqual(r["听法"], "待编续命")
        self.assertEqual(r["变更态"], "待编")

        # 编译队任务终态必须可核为失败
        self.assertEqual(self.latest_job()["state"], "失败")
        # 变更行必须仍是待编，不得写成已失败
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "待编")
        # 收口后有效格条数不得比注入前多
        after = self.snapshot(key="chg-fail-spike")
        self.assertEqual(after["valid_count"], before["valid_count"])

        # 同一变更再触发未命中编译，必须允许
        hit = self.c.post(
            f"{API}/命中判",
            json={"工程ID": 1, "键摘要": "chg-fail-spike", "强制未命中": True,
                  "变更摘要": "chg-fail-spike"},
        ).json()
        self.assertEqual(hit["结果"], "完成")
        self.assertEqual(hit["命中"], "否")
        again = self.snapshot(key="chg-fail-spike")
        self.assertEqual(len(again["key_valid"]), 1)

    def test_台账失败迹与变更态同一窗(self):
        self.set_mode("待编续命")
        self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        ev = self.latest_event()
        self.assertEqual(ev["kind"], "失败收口")
        self.assertIn("变更态=待编", ev["detail"])
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "待编")


class Test改失败档(FailCloseBase):
    def test_失败可核且无重开迹二次开编被拒(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        before = self.snapshot(key="chg-fail-spike")

        r = self.inject("chg-fail-spike")
        self.assertEqual(r["变更态"], "失败")
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "失败")
        self.assertEqual(self.latest_job()["state"], "失败")
        # 有效格不增
        self.assertEqual(self.snapshot()["valid_count"], before["valid_count"])

        # 再次命中判：无显式重开迹必须拒绝，不得静默开编
        denied = self.c.post(
            f"{API}/命中判",
            json={"工程ID": 1, "键摘要": "chg-fail-spike",
                  "变更摘要": "chg-fail-spike"},
        ).json()
        self.assertEqual(denied["结果"], "拒绝")
        self.assertEqual(self.latest_job()["state"], "失败")
        # 拒绝期间不得落出新格
        self.assertEqual(self.snapshot()["valid_count"], before["valid_count"])
        # 态不得假装还在待编队列
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "失败")

    def test_显式重开迹后才能再编(self):
        self.set_mode("改失败")
        chg = self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        cid = chg["id"]

        # 待编态重开应被拒（重开口只认失败态）
        self.set_mode("待编续命")
        chg2 = self.add_change("chg-reopen-guard")
        bad = self.c.post(f"{API}/变更加/重开", json={"工程ID": 1, "变更ID": chg2["id"]}).json()
        self.assertEqual(bad["结果"], "失败")

        self.set_mode("改失败")
        ok = self.c.post(f"{API}/变更加/重开", json={"工程ID": 1, "变更ID": cid}).json()
        self.assertEqual(ok["state"], "待编")
        self.assertEqual(ok["reopen_count"], 1)
        self.assertEqual(self.latest_event()["kind"], "重开")

        hit = self.c.post(
            f"{API}/命中判",
            json={"工程ID": 1, "键摘要": "chg-fail-spike", "强制未命中": True,
                  "变更摘要": "chg-fail-spike"},
        ).json()
        self.assertEqual(hit["结果"], "完成")
        self.assertEqual(len(self.snapshot(key="chg-fail-spike")["key_valid"]), 1)

    def test_失败态拨不回待编续命(self):
        # 眼前失败后已改成失败态：只切听法不重开，态必须仍是失败
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        self.set_mode("待编续命")
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "失败")
        denied = self.c.post(
            f"{API}/命中判",
            json={"工程ID": 1, "键摘要": "chg-fail-spike",
                  "变更摘要": "chg-fail-spike"},
        ).json()
        self.assertEqual(denied["结果"], "拒绝")


class Test拨档反转与同构第二遍(FailCloseBase):
    def test_待编续命两遍不改口拨对面后反转(self):
        self.set_mode("待编续命")
        # 再造一条同样会失败的新路径走第二遍：同一会话两条同构失败
        for digest in ("chg-fail-spike", "chg-fail-spike-2"):
            self.add_change(digest)
            r = self.inject(digest)
            self.assertEqual(r["变更态"], "待编")
            self.assertEqual(self.change_row(digest)["state"], "待编")
            self.assertEqual(self.latest_job()["state"], "失败")
        # 同一次失败收口只能一种变更态
        rows = self.c.get(f"{API}/变更加").json()["列表"]
        self.assertEqual({x["state"] for x in rows}, {"待编"})

        # 把听法拨到对面，再走一条同构失败，去向必须反过来
        self.set_mode("改失败")
        self.add_change("chg-fail-spike-3")
        r3 = self.inject("chg-fail-spike-3")
        self.assertEqual(r3["变更态"], "失败")
        self.assertEqual(self.change_row("chg-fail-spike-3")["state"], "失败")
        # 拨档不追溯旧行：前两条仍待编
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "待编")
        self.assertEqual(self.change_row("chg-fail-spike-2")["state"], "待编")

    def test_改失败两遍不改口(self):
        self.set_mode("改失败")
        for digest in ("chg-fail-spike", "chg-fail-spike-2"):
            self.add_change(digest)
            r = self.inject(digest)
            self.assertEqual(r["变更态"], "失败")
            self.assertEqual(self.change_row(digest)["state"], "失败")

    def test_听法非法值拒收(self):
        r = self.c.post(f"{API}/策钉页", json={"失败收口": "随便拨"})
        self.assertEqual(r.json()["结果"], "失败")
        self.assertIn(self.c.get(f"{API}/策钉页").json()["fail_close"],
                      ("待编续命", "改失败"))

    def test_注入点只认两档(self):
        self.add_change("chg-fail-spike")
        r = self.c.post(
            f"{API}/失败注",
            json={"工程ID": 1, "键摘要": "k", "变更摘要": "chg-fail-spike",
                  "注入点": "半路"},
        )
        self.assertEqual(r.status_code, 422)
        # 被拒不得留下任务行
        self.assertFalse([j for j in self.c.get(f"{API}/编译队").json()["列表"]
                          if j["kind"] == "失败注"])


class Test纹后回滚与条数(FailCloseBase):
    def test_纹后注入先回滚半截格再谈变更态(self):
        self.set_mode("待编续命")
        self.add_change("chg-fail-spike")
        before = self.snapshot(key="chg-fail-spike")
        r = self.inject("chg-fail-spike", point="纹后")
        self.assertTrue(r["回滚"])
        after = self.snapshot(key="chg-fail-spike")
        # 失败当拍不得留下失败却已经有效的新格
        self.assertEqual(after["key_valid"], [])
        self.assertEqual(after["valid_count"], before["valid_count"])
        # 半截产物纹一并回滚
        arts = self.c.get(f"{API}/产物纹").json()["列表"]
        self.assertFalse([a for a in arts if a["name"].startswith("half-")])
        # 任务仍是失败终态
        self.assertEqual(self.latest_job()["state"], "失败")

    def test_改失败档纹后同样无残留(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        before = self.snapshot()
        self.inject("chg-fail-spike", point="纹后")
        self.assertEqual(self.snapshot()["valid_count"], before["valid_count"])
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "失败")


class Test半败注未定(FailCloseBase):
    def test_注入点未确认断开整体退回(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        before = self.snapshot(key="chg-fail-spike")

        real_now = build.now
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            if calls["n"] == 3:  # 半截格与纹写入后、收口确认前断开
                raise RuntimeError("失败注入未确认")
            return real_now()

        build.now = boom
        try:
            with self.assertRaises(RuntimeError):
                self.inject("chg-fail-spike", point="纹后")
        finally:
            build.now = real_now

        # 变更态和缓存成员一起退回，停在失败注入未确认
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "待编")
        self.assertEqual(self.snapshot()["valid_count"], before["valid_count"])
        self.assertFalse(self.snapshot(key="chg-fail-spike")["key_valid"])
        kinds = [e["kind"] for e in self.c.get(f"{API}/台账读").json()["列表"]]
        self.assertNotIn("失败收口", kinds)  # 未确认不得留收口迹
        self.assertFalse([j for j in self.c.get(f"{API}/编译队").json()["列表"]
                          if j["kind"] == "失败注"])


class Test成功对照袋(FailCloseBase):
    def _ok_bag_under(self, mode):
        self.set_mode(mode)
        self.add_change("ok-chg-pass")
        before = self.snapshot()
        r = self.c.post(
            f"{API}/命中判",
            json={"工程ID": 1, "键摘要": "ok-chg-pass", "强制未命中": True,
                  "变更摘要": "ok-chg-pass"},
        ).json()
        self.assertEqual(r["结果"], "完成")
        # 落到有效格和产物纹
        self.assertEqual(len(self.snapshot(key="ok-chg-pass")["key_valid"]), 1)
        arts = self.c.get(f"{API}/产物纹").json()["列表"]
        self.assertTrue([a for a in arts if a["fingerprint"].startswith("fp-pass")])
        # 成功袋的态不得被写成失败
        self.assertEqual(self.change_row("ok-chg-pass")["state"], "待编")
        self.assertEqual(self.snapshot()["valid_count"], before["valid_count"] + 1)
        fp = self.snapshot(key="ok-chg-pass")["key_valid"][0]["artifact_fp"]
        chk = self.c.post(f"{API}/指纹核", json={"工程ID": 1, "指纹": fp}).json()
        self.assertEqual(chk["结果"], "一致")

    def test_两档下成功袋都落有效格与纹(self):
        self._ok_bag_under("待编续命")
        self.setUp()
        self._ok_bag_under("改失败")

    def test_失败主袋不污染成功袋(self):
        self.set_mode("改失败")
        self.add_change("ok-chg-pass")
        self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        self.assertEqual(self.change_row("ok-chg-pass")["state"], "待编")
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "失败")


class Test工程乙隔离与切册往返(FailCloseBase):
    def test_甲失败不改乙且切回不丢态(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike", pid=1)
        self.add_change("chg-fail-spike-b", pid=2, path="pkg/edge/b.c")
        self.inject("chg-fail-spike", pid=1)

        # 构工乙的变更袋原样
        self.assertEqual(self.change_row("chg-fail-spike-b", pid=2)["state"], "待编")
        # 乙册没有甲的失败任务
        self.assertFalse([j for j in self.c.get(f"{API}/编译队?工程ID=2").json()["列表"]
                          if j["kind"] == "失败注"])

        # 工程册转到乙确认原样，再转回甲
        b_rows = self.c.get(f"{API}/变更加?工程ID=2").json()["列表"]
        self.assertTrue([x for x in b_rows if x["digest"] == "chg-fail-spike-b"])
        self.assertEqual(self.change_row("chg-fail-spike", pid=1)["state"], "失败")

    def test_连刷两帧态不跳变(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        f1 = self.c.get(f"{API}/变更加").json()["列表"]
        f2 = self.c.get(f"{API}/变更加").json()["列表"]
        self.assertEqual(f1, f2)


class Test持久化与半编途(FailCloseBase):
    def test_关标签再进听法与迹仍一致(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        self.inject("chg-fail-spike")
        # 模拟关掉标签再进：全新客户端重读
        with TestClient(app) as fresh:
            self.assertEqual(fresh.get(f"{API}/策钉页").json()["fail_close"], "改失败")
            row = [x for x in fresh.get(f"{API}/变更加").json()["列表"]
                   if x["digest"] == "chg-fail-spike"][0]
            self.assertEqual(row["state"], "失败")
            self.assertEqual(fresh.get(f"{API}/编译队").json()["列表"][0]["state"], "失败")

    def test_半编途失败不替代变更态(self):
        self.set_mode("改失败")
        self.add_change("chg-fail-spike")
        h = self.c.post(f"{API}/半编途/起",
                        json={"工程ID": 1, "目标键": "chg-fail-spike"}).json()
        r = self.c.post(f"{API}/半编途/收",
                        json={"半编ID": h["半编ID"], "成功": False}).json()
        self.assertEqual(r["半编态"], "失败")
        # 半编失败不得拿来改写本次变更态
        self.assertEqual(self.change_row("chg-fail-spike")["state"], "待编")


class Test旧库迁移(unittest.TestCase):
    def test_旧schema补列(self):
        old = pathlib.Path(_tmp) / "old.db"
        old.unlink(missing_ok=True)
        # 迁移函数走真实文件连接，绕开测试内存连接替身
        real_connect = dbmod.connect
        dbmod.connect = lambda: sqlite3.connect(old)
        try:
            conn = sqlite3.connect(old)
            conn.executescript(
                """
                CREATE TABLE policy (id INTEGER PRIMARY KEY CHECK (id=1), max_entries INTEGER,
                  ttl_min INTEGER, auto_invalidate TEXT, freeze TEXT);
                CREATE TABLE changes (id INTEGER PRIMARY KEY, project_id INTEGER, path TEXT,
                  digest TEXT, state TEXT, at TEXT);
                INSERT INTO policy VALUES (1, 8, 60, '是', '否');
                """
            )
            conn.commit()
            migrate(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(policy)")}
            ccols = {r[1] for r in conn.execute("PRAGMA table_info(changes)")}
            self.assertIn("fail_close", cols)
            self.assertIn("reopen_count", ccols)
            self.assertEqual(
                conn.execute("SELECT fail_close FROM policy").fetchone()[0], "待编续命"
            )
            conn.close()
        finally:
            dbmod.connect = real_connect


if __name__ == "__main__":
    unittest.main(verbosity=2)
