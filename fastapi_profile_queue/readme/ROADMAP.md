- *Send Webhook Notification* to a fixed URL, without *To the Callback URL*, is still sent
  once by Odoo itself.
- The calls to the external systems are not signed.
- The job about a new record is saved right after the record, not with it: its
  `callback_url` is not known before.
- The external system is not told when a call done in the background ends, it has to read
  the result.
- Files cannot be sent in the background.
