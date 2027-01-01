In an API profile, *Jobs* shows the calls that are waiting or failed, in both
directions. The managers of the job queue are told when a call fails.

## Calls to the external systems

*Related*, in a job, opens the record that changed. *Callback URLs*, in the resource of the
profile, shows the last error of each record.

A call fails after one day without success. Once the external system works again, select
the failed jobs and use *Requeue Jobs*. A job is skipped when the external system already
has newer values.

For the external system:

- Answer with a status 2xx within 10 seconds. After any other answer, the call is sent
  again.
- The same call may come twice, e.g. when your answer was lost. Its `webhook-id` header is
  the same: skip the ones you already have.
- The next changes of a record wait until you accept the first one, or until it fails.
- The values are the ones of the record when it changed.

## Calls from the external systems

Add the header `Prefer: respond-async` to create or update a record, or to use an action:

```
POST /vendor-a/v1/purchase-orders/confirm?vendor_ref=SO-0042
Prefer: respond-async
```

Odoo answers at once with the status 202. The header `Location` has the address of the
result:

```json
{"id": "0b1f...", "state": "pending", "status_code": null, "response": null}
```

```
GET /vendor-a/v1/jobs/status?id=0b1f...
```

```json
{"id": "0b1f...", "state": "done", "status_code": 200, "response": {"number": "P00042", "state": "purchase"}}
```

| `state` | Status | Meaning |
|---|---|---|
| `pending` | 202 | Not done yet, read it again later |
| `done` | 200 | `status_code` and `response` are the ones of the call without the header |
| `failed` | 200 | Nothing is changed, `status_code` and `response` give the error |
| `cancelled` | 200 | An administrator cancelled the call |

- A wrong API key or a call that does not follow the documentation is refused at once, as
  without the header.
- The calls with the same key are done in their order, when each one is sent after the
  status 202 of the one before. The other ones are done in any order: wait for the result
  of a call when the next one needs it, e.g. create a vendor, then its first order.
- Searches and files are not done in the background, the header is ignored.
- The result can be read during 30 days.

### Get the result without asking for it

When the profile has *Send Job Results*, Odoo sends the result once the call ends, done,
failed or cancelled:

```
POST /vendor-a/v1/purchase-orders
Prefer: respond-async
```

```json
{
  "callback_url": "https://vendor-a.example.com/odoo/results?token=...",
  "vendor_ref": "SO-0042",
  "vendor": {"vat": "0105551234567"}
}
```

- The result is sent to the `callback_url` of the call. An action, or an update without
  it, uses the one given before for the record. Nothing is sent when there is none, or when
  the profile does not allow it.
- The body is the one of `jobs/status`, with the same `id` as the status 202. It has no
  `_action` nor `_model`, unlike the calls of the automation rules at the same address.
- It is sent again until you accept it, as the other calls to the external systems. The
  result may come before the status 202, and more than once.
- `failed` can become `done` later, when an administrator does the call again: you get the
  new result.
- The `callback_url` is also the one of the record, for its next changes.
- When nothing comes, read `jobs/status`: your system may have been down for too long.

When a call fails, *Exception Information* gives the error in the job. Fix the cause in
Odoo, then use *Requeue Job*: the external system reads the new result at the same
address. Do not do it when newer values were sent since, the old ones would replace them.

*API Logs* has the call with its status 202, the result is only in the job. The call is done
with the user and the configuration the profile has when the job starts: it fails when the
profile does not accept it anymore, e.g. a field has another name.
