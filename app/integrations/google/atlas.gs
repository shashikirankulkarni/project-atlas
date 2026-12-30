/**
 * Atlas: Gmail and Calendar context, from your own Google account.
 *
 * Runs every 15 minutes under your account (Google Apps Script, free). It sends Atlas:
 *   - new emails that carry your "Atlas" label: sender, subject and a 240-character preview (never the full text).
 *     Only labelled mail is read, so a stranger's email can't reach Atlas unless your own Gmail filter labels it,
 *   - your calendars (those ticked in Google Calendar) for the next 36 hours: title, start and end.
 * Nothing else is read or sent. Stop it any time: Triggers (clock icon) → delete the trigger.
 *
 * Access is read-only (see appsscript.json): Gmail read, Calendar read, calling Atlas, and the 15-minute timer.
 *
 * Setup:
 *   1. In Gmail, create a label named Atlas, and filters that apply it to the mail you want Atlas to see
 *      (for example from your bank, electricity board, insurer, airline). Filters only: Atlas never labels anything.
 *   2. Paste your private Atlas link below, Save, choose `setup` and press Run, then allow access.
 */

const ATLAS_LINK = 'PASTE_YOUR_ATLAS_LINK_HERE'; // the "🔗 Gmail and Calendar" link from Atlas in Telegram

const TZ = 'Asia/Kolkata';
const fmt = (d) => Utilities.formatDate(d, TZ, "yyyy-MM-dd'T'HH:mm");

function setup() {
  ScriptApp.getProjectTriggers().forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('sync').timeBased().everyMinutes(15).create();
  sync();
}

function sync() {
  if (!/^https:\/\/.+\/signal\/[0-9a-f]{40}$/.test(ATLAS_LINK)) throw new Error('Paste your Atlas link into ATLAS_LINK first.');
  const props = PropertiesService.getUserProperties();
  const since = Number(props.getProperty('since') || Date.now() - 2 * 3600 * 1000);
  const startedAt = Date.now();

  // Gmail API, read-only: list new messages labelled Atlas, then read only From, Subject and Gmail's own preview (snippet).
  const emails = [];
  const list = Gmail.Users.Messages.list('me', { q: 'label:atlas newer_than:1d', maxResults: 25 });
  (list.messages || []).forEach((ref) => {
    const m = Gmail.Users.Messages.get('me', ref.id, { format: 'metadata', metadataHeaders: ['From', 'Subject'] });
    const at = Number(m.internalDate);
    if (at <= since) return;
    const header = (name) => ((m.payload.headers || []).find((h) => h.name === name) || {}).value || '';
    emails.push({
      id: m.id,
      from: header('From').replace(/<.*>/, '').replace(/"/g, '').trim().slice(0, 80),
      subject: (header('Subject') || '(no subject)').slice(0, 150),
      preview: (m.snippet || '').slice(0, 240),
      at: fmt(new Date(at)),
    });
  });

  const now = new Date();
  const until = new Date(now.getTime() + 36 * 3600 * 1000);
  // Every calendar shown in Google Calendar (ticked in the side list), not only the main one.
  const events = CalendarApp.getAllCalendars()
    .filter((c) => c.isSelected() && !c.isHidden())
    .reduce((all, c) => all.concat(c.getEvents(now, until)), [])
    .filter((e) => e.getMyStatus() !== CalendarApp.GuestStatus.NO)
    .sort((x, y) => x.getStartTime() - y.getStartTime())
    .slice(0, 40)
    .map((e) => ({ id: e.getId(), title: e.getTitle().slice(0, 120), start: fmt(e.getStartTime()), end: fmt(e.getEndTime()), all_day: e.isAllDayEvent() }));

  const res = UrlFetchApp.fetch(ATLAS_LINK, {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify({ source: 'google', emails: emails.slice(0, 30), events }),
    muteHttpExceptions: true,
  });
  if (res.getResponseCode() === 200) props.setProperty('since', String(startedAt));
  else console.warn('Atlas answered ' + res.getResponseCode());
}
