// Paste into script.google.com while signed in as the N4L Gmail account.
// Project Settings → Script properties → SECRET = the same value as
// GMAIL_WEBHOOK_SECRET on Render.
// Run testSend once in the editor to grant Gmail permission.
// Deploy → Manage deployments → pencil → New version → Deploy.

function doGet() {
  return ContentService.createTextOutput("n4l mail ok");
}

function testSend() {
  GmailApp.sendEmail(
    Session.getActiveUser().getEmail(),
    "N4L test",
    "If you got this, Gmail sending works."
  );
}

function doPost(e) {
  const secret = PropertiesService.getScriptProperties().getProperty("SECRET");
  const data = _payload(e);
  if (!secret || !data.secret || data.secret !== secret) {
    console.log("skip: missing or wrong secret");
    throw new Error("forbidden");
  }
  if (!data.to) {
    console.log("skip: no recipient");
    throw new Error("missing to");
  }
  console.log("sending code to " + data.to);
  GmailApp.sendEmail(data.to, data.subject || "N4L", data.body || "", { name: "N4L" });
  return ContentService.createTextOutput("ok");
}

function _payload(e) {
  if (e && e.parameter && (e.parameter.to || e.parameter.secret)) {
    return e.parameter;
  }
  if (e && e.postData && e.postData.contents) {
    try {
      return JSON.parse(e.postData.contents);
    } catch (err) {
      return {};
    }
  }
  return {};
}
