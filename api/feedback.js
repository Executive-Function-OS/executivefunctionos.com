const {
  isHoneypotTripped,
  sanitizeHeader,
  sanitizeText,
  sendIntakeEmail,
  sendResponse,
} = require("./_intake_mailer");

/**
 * Serverless handler for Unified EFOS Workspace (v2) feedback & hashed trace counts.
 * Accepts JSON POSTs, optionally forwards to FEEDBACK_WEBHOOK_URL (e.g. Google Sheet Apps Script),
 * and dispatches structured intake email via _intake_mailer when SMTP is configured.
 */
module.exports = async function handler(req, res) {
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    sendResponse(req, res, 405, false, "Method not allowed.", "/demo-workspace.html");
    return;
  }

  let body = req.body;
  if (typeof body === "string") {
    try {
      body = JSON.parse(body);
    } catch {
      sendResponse(req, res, 400, false, "Invalid JSON payload.", "/demo-workspace.html");
      return;
    }
  }
  if (!body || typeof body !== "object") {
    body = {};
  }

  if (isHoneypotTripped(body)) {
    sendResponse(req, res, 200, true, "Submitted.", "/demo-workspace.html");
    return;
  }

  const prefsOnly = Boolean(body.preferencesOnly);
  const packId = sanitizeHeader(body.packId, 64) || "efos-workspace";
  const sandboxId = sanitizeHeader(body.sandboxId, 64) || "default";
  const privacyTier = sanitizeHeader(body.privacyTier, 40) || "public_sanitized";
  const recipient = sanitizeHeader(body.recipient, 120) || "anonymous";

  const rawTrace = body.traceSummary && typeof body.traceSummary === "object" ? body.traceSummary : {};
  const payload = {
    type: "workspace-feedback-v3",
    schemaVersion: sanitizeHeader(body.schemaVersion, 40) || "efos-feedback-v3-unified",
    submittedAt: sanitizeHeader(body.submittedAt, 64) || new Date().toISOString(),
    packId,
    sandboxId,
    privacyTier,
    recipient,
    preferencesOnly: prefsOnly,
    updateFormat: sanitizeHeader(body.updateFormat, 120),
    captureMode: sanitizeHeader(body.captureMode, 120),
    textSize: sanitizeHeader(body.textSize, 40),
    theme: sanitizeHeader(body.theme, 40),
    detailLevel: sanitizeHeader(body.detailLevel, 120),
    detailNote: sanitizeText(body.detailNote, 2000),
    mostUsefulView: sanitizeHeader(body.mostUsefulView, 120),
    parkedCount: Number.isFinite(Number(body.parkedCount)) ? Number(body.parkedCount) : 0,
    streakDays: Number.isFinite(Number(body.streakDays)) ? Number(body.streakDays) : 1,
    traceSummary: {
      totalEvents: Number.isFinite(Number(rawTrace.totalEvents)) ? Number(rawTrace.totalEvents) : 0,
      counts: rawTrace.counts && typeof rawTrace.counts === "object" ? rawTrace.counts : {},
    },
    caseAnswers: prefsOnly || !body.caseAnswers || typeof body.caseAnswers !== "object"
      ? {}
      : body.caseAnswers,
  };

  const webhookUrl = process.env.FEEDBACK_WEBHOOK_URL;
  const hasSmtp = Boolean(process.env.SMTP_USER && process.env.SMTP_PASS);

  try {
    let delivered = false;

    if (webhookUrl) {
      const hookRes = await fetch(webhookUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!hookRes.ok) {
        throw new Error(`Webhook responded HTTP ${hookRes.status}`);
      }
      delivered = true;
    }

    if (hasSmtp || !delivered) {
      await sendIntakeEmail({
        subject: `[FEEDBACK] EFOS v2 (${packId} · ${sandboxId})`,
        summaryLines: [
          "New EFOS Unified Workspace Feedback Submission",
          `Pack: ${packId} (sandbox: ${sandboxId}, tier: ${privacyTier})`,
          `Recipient: ${recipient} (Privacy-Membrane mode: ${prefsOnly})`,
          `Submitted: ${payload.submittedAt}`,
          `Layout density: ${payload.updateFormat || "(not set)"}`,
          `Capture mode: ${payload.captureMode || "(not set)"}`,
          `Display: ${payload.textSize || ""} / ${payload.theme || ""}`,
          `Detail level: ${payload.detailLevel || "(not set)"}`,
          `Detail note: ${payload.detailNote || "(none)"}`,
          `Most valuable part: ${payload.mostUsefulView || "(not set)"}`,
          `Streak / Trace events: ${payload.streakDays}d / ${payload.traceSummary.totalEvents} events`,
        ],
        payload,
      });
    }

    sendResponse(req, res, 200, true, "Submitted.", "/demo-workspace.html");
  } catch (err) {
    console.error("Feedback submission failed:", err && err.message ? err.message : err);
    sendResponse(
      req,
      res,
      500,
      false,
      "Could not deliver submission right now. Please try again in a moment.",
      "/demo-workspace.html"
    );
  }
};
