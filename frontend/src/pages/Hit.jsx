import React, { useState } from "react";
import { api } from "../api";

export default function Hit() {
  const [key, setKey] = useState("chg-fail-spike");
  const [digest, setDigest] = useState("chg-fail-spike");
  const [force, setForce] = useState(false);
  const [point, setPoint] = useState("落格前");
  const [reopenId, setReopenId] = useState(1);
  const [msg, setMsg] = useState("");
  const go = async () => {
    const r = await api.hit({ 工程ID: 1, 键摘要: key, 强制未命中: force, 变更摘要: digest || null });
    setMsg(JSON.stringify(r, null, 2));
  };
  const inject = async () => {
    const r = await api.failInject({
      工程ID: 1,
      键摘要: key,
      变更摘要: digest || null,
      注入点: point,
    });
    setMsg(JSON.stringify(r, null, 2));
  };
  const reopen = async () => {
    const r = await api.reopen({ 工程ID: 1, 变更ID: reopenId });
    setMsg(JSON.stringify(r, null, 2));
  };
  return (
    <div>
      <h1>命中判</h1>
      <p className="lead">按键摘要裁决命中复用或未命中落格；失败收口听法在策钉页切换。</p>
      <div className="row">
        <label>键摘要<input value={key} onChange={(e) => setKey(e.target.value)} /></label>
        <label>变更摘要（chg-fail-spike）<input value={digest} onChange={(e) => setDigest(e.target.value)} /></label>
        <label>强制未命中
          <select value={force ? "是" : "否"} onChange={(e) => setForce(e.target.value === "是")}>
            <option>否</option><option>是</option>
          </select>
        </label>
        <button onClick={go}>裁决</button>
      </div>
      <h2 style={{ marginTop: 24, fontSize: 16 }}>失败收口（夹具）</h2>
      <div className="row">
        <label>注入点
          <select value={point} onChange={(e) => setPoint(e.target.value)}>
            <option value="落格前">落格前</option>
            <option value="纹后">纹后（先落半截格再回滚）</option>
          </select>
        </label>
        <button className="secondary" onClick={inject}>注入任务失败</button>
      </div>
      <h2 style={{ marginTop: 24, fontSize: 16 }}>显式重开迹</h2>
      <div className="row">
        <label>变更ID<input type="number" value={reopenId} onChange={(e) => setReopenId(+e.target.value || 1)} /></label>
        <button className="secondary" onClick={reopen}>重开失败变更</button>
      </div>
      {msg && <div className="msg">{msg}</div>}
    </div>
  );
}
