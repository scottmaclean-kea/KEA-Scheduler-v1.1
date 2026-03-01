export async function runAudit({ scheduleFile, zipFile }) {
  const form = new FormData();
  form.append("schedule", scheduleFile);
  form.append("preferences_zip", zipFile);

  const res = await fetch("/api/audit", { method: "POST", body: form });
  if (!res.ok) throw new Error(`Audit failed: ${res.status}`);
  return res.json();
}
