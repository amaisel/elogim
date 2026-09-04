// Paste into script.google.com while signed in as the N4L Gmail account.
// Project Settings → Script properties → SECRET = the same value as
// GMAIL_WEBHOOK_SECRET on Render.
// Run testSend once in the editor to grant Gmail permission.
// Deploy → New deployment → Web app → Execute as: Me → Who has access: Anyone.

function doGet() {
  return ContentService.createTextOutput("n4l mail ok");
}

function testSend() {
  MailApp.sendEmail(
    Session.getActiveUser().getEmail(),
    "N4L test",
    "If you got this, Gmail sending works."
  );
}

function doPost(e) {
  const secret = PropertiesService.getScriptProperties().getProperty("SECRET");
  if (!e || !e.postData || !e.postData.contents) {
    return ContentService.createTextOutput("expected POST json");
  }
  const data = JSON.parse(e.postData.contents);
  if (!secret || data.secret !== secret) {
    return ContentService.createTextOutput("forbidden");
  }
  MailApp.sendEmail({
    to: data.to,
    subject: data.subject,
    body: data.body,
    name: "N4L",
  });
  return ContentService.createTextOutput("ok");
}
