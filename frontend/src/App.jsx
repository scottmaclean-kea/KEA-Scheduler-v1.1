import React, { useMemo, useState } from "react";
import { runAudit } from "./api.js";

function Table({ rows }) {
  if (!rows?.length) return null;
  const cols = Object.keys(rows[0]);

  return (
    <div style={{ overflowX: "auto", border: "1px solid #ddd", borderRadius: 12 }}>
      <table style={{ borderCollapse: "collapse", width: "100%" }}>
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c} style={{ textAlign: "left", padding: 8, borderBottom: "1px solid #eee", position: "sticky", top: 0, background: "#fff" }}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, idx) => (
            <tr key={idx}>
              {cols.map((c) => (
                <td key={c} style={{ padding: 8, borderBottom: "1px solid #f2f2f2", whiteSpace: "nowrap" }}>
                  {r[c] === null || r[c] === undefined ? "" : String(r[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function App() {
  const [schedule, setSchedule] = useState(null);
  const [zip, setZip] = useState(null);
  const [result, setResult] = useState(null);
  const [err, setErr] = useState("");
  const [showTable, setShowTable] = useState(false);

  async function onRun() {
    setErr("");
    setResult(null);
    setShowTable(false);
    if (!schedule || !zip) {
      setErr("Upload BOTH the schedule XLSX and the preferences ZIP.");
      return;
    }
    try {
      const data = await runAudit({ scheduleFile: schedule, zipFile: zip });
      setResult(data);
    } catch (e) {
      setErr(e?.message || "Unknown error");
    }
  }

  const coverage = result?.coverage;
  const dist = result?.distribution?.assigned_total_counts;
  const highlights = result?.highlights;

  const distLines = useMemo(() => {
    if (!dist) return "";
    return Object.entries(dist)
      .sort((a,b) => Number(a[0]) - Number(b[0]))
      .map(([k,v]) => `${k}: ${v}`)
      .join("\n");
  }, [dist]);

  return (
    <div style={{ fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Arial", padding: 24, maxWidth: 1100 }}>
      <h1>Schedule Audit (v2)</h1>
      <p>Uploads: schedule XLSX + preference sheets ZIP → outputs coverage, N adherence, and 0600/2400 allowance compliance.</p>

      <div style={{ display: "grid", gap: 12, marginBottom: 16 }}>
        <label>
          <b>Schedule XLSX</b><br />
          <input type="file" accept=".xlsx" onChange={(e) => setSchedule(e.target.files?.[0] || null)} />
        </label>

        <label>
          <b>Preferences ZIP</b><br />
          <input type="file" accept=".zip" onChange={(e) => setZip(e.target.files?.[0] || null)} />
        </label>

        <button onClick={onRun} style={{ padding: "10px 14px", width: 180 }}>Run Audit</button>
      </div>

      {err && <div style={{ color: "crimson", marginBottom: 12 }}><b>Error:</b> {err}</div>}

      {coverage && (
        <div style={{ display: "grid", gap: 12 }}>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div style={{ border: "1px solid #ddd", borderRadius: 12, padding: 12 }}>
              <b>Coverage</b>
              <div>Cells total: {coverage.cells_total}</div>
              <div>Blanks: {coverage.cells_blank}</div>
              <div>Blank rate: {(coverage.blank_rate * 100).toFixed(2)}%</div>
            </div>

            <div style={{ border: "1px solid #ddd", borderRadius: 12, padding: 12 }}>
              <b>Assigned totals distribution</b>
              <pre style={{ marginTop: 8, whiteSpace: "pre-wrap" }}>{distLines}</pre>
            </div>
          </div>

          <div style={{ border: "1px solid #ddd", borderRadius: 12, padding: 12 }}>
            <b>Top misses vs requested N</b>
            <pre style={{ marginTop: 8, whiteSpace: "pre-wrap" }}>
              {JSON.stringify(highlights?.top_requestedN_misses || [], null, 2)}
            </pre>
          </div>

          <div style={{ border: "1px solid #ddd", borderRadius: 12, padding: 12 }}>
            <b>Top unwanted 0600/2400 beyond allowance</b>
            <pre style={{ marginTop: 8, whiteSpace: "pre-wrap" }}>
              {JSON.stringify(highlights?.top_unwanted_0600_2400 || [], null, 2)}
            </pre>
          </div>

          <div style={{ border: "1px solid #ddd", borderRadius: 12, padding: 12 }}>
            <b>Blank slots sample</b>
            <pre style={{ marginTop: 8, whiteSpace: "pre-wrap" }}>
              {JSON.stringify(highlights?.blank_slots_sample || [], null, 2)}
            </pre>
          </div>

          <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
            <button onClick={() => setShowTable((v) => !v)} style={{ padding: "10px 14px" }}>
              {showTable ? "Hide full table" : "Show full table"}
            </button>
            <span style={{ color: "#555" }}>Full table = per-physician metrics (scrollable).</span>
          </div>

          {showTable && <Table rows={result?.table || []} />}
        </div>
      )}
    </div>
  );
}
