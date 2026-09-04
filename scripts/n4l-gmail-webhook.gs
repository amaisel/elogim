// Paste into script.google.com while signed in as the N4L Gmail account.
// Project Settings → Script properties → SECRET = the same value as
// GMAIL_WEBHOOK_SECRET on Render.
// Deploy → New deployment → Web app → Execute as: Me → Who has access: Anyone.

function doPost(e) {
  const secret = PropertiesService.getScriptProperties().getProperty("SECRET");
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
