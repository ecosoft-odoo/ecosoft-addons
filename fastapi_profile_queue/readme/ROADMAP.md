- *Send Webhook Notification* to a fixed URL, without *To the Callback URL*, is still sent
  once by Odoo itself.
- The calls to the external systems are not signed.
- The job about a new record is saved right after the record, not with it: its
  `callback_url` is not known before.
- Files cannot be sent in the background.
- When the result of a refused creation cannot be sent, the reason is not shown: there is no
  record to save it for.
