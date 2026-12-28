Send the API key in every call: `Authorization: Bearer <api_key>`. When the server
hosts several databases, also send `X-Odoo-Database: <db_name>`.

## Search

```
GET /vendor-a/v1/purchase-orders?vendor.vat=0105551234567&state=draft&limit=20
```

```json
{
  "count": 1,
  "items": [
    {
      "number": "P00042",
      "vendor": {"vat": "0105551234567"},
      "lines": [{"product": {"default_code": "A1"}, "qty": 2.0}]
    }
  ]
}
```

- The filters of a field depend on its type:

  | Filter | Fields | Meaning |
  |---|---|---|
  | `state=draft` | All but dates | Equal |
  | `state_in=draft,sent` | Texts, integers, selections, lookup keys | Any of the values |
  | `name=A&name=B` | The same ones | Any of the values, for the ones with a comma |
  | `amount_gt=1000`, `amount_lt=1000` | Numbers, dates | More, less |
  | `amount_gte=1000`, `amount_lte=1000` | Numbers, dates | The same, or equal |
  | `number_contains=P000` | Texts, lookup keys | Has this text, in upper or lower case |

- All the filters must match, but the ones starting with `or.`: at least one of these. The
  orders of the vendor A, or over 1000: `or.vendor.name=A&or.amount_gt=1000`. The same,
  confirmed only: `or.vendor.name=A&or.amount_gt=1000&state=purchase`.
- `sort=-order_date,number` sorts by the date, the last one first, then by the number. The
  fields of the record with a filter can be used, not the ones of related records.
- The fields of related records have the same filters, with their path:
  `lines.qty_gt=10` or `vendor.country.code=TH`. The orders with a line of more than 10 A1:
  `lines.product.default_code=A1&lines.qty_gt=10`. One line has to match all the
  conditions on the lines, except the ones with `or.`: each is on its own.
- `limit` and `offset` give the page, `count` is the total number of records.
- Dates with time are in UTC. A date sent without time zone is read as UTC.

## Create

```
POST /vendor-a/v1/purchase-orders
```

```json
{
  "vendor": {"vat": "0105551234567"},
  "lines": [{"product": {"default_code": "A1"}, "qty": 2}]
}
```

The answer is the created record. Each lookup must match exactly one record, else
nothing is created.

When the resource has a key, a call sent twice gives an error 409: the record of the
first call exists.

When the profile allows to create a related record that does not exist, give the values of
the new one with its lookup keys. They are ignored when the record exists:

```json
{
  "vendor": {"vat": "0105551234567", "name": "New Vendor", "phone": "02-111-1111"}
}
```

## Create or update

```
PUT /vendor-a/v1/purchase-orders
```

The body is the one of a creation, with the key of the external system. The record with
this key is updated, else it is created: the status is 200 or 201. Fields that are not
given do not change. **Lists are replaced by the ones of the call**, lines included: use
the update below to change some of the lines.

## Update

The key of the record is in the address, the body has only the fields to change:

```
PATCH /vendor-a/v1/purchase-orders?vendor_ref=SO-0042
```

```json
{
  "order_date": "2026-02-01"
}
```

Fields that are not given do not change, `null` empties a field.

Lists need a `mode`, that says what happens to the current records. A list alone, as when
creating, is refused:

```json
{
  "lines": {
    "mode": "update",
    "records": [{"product": {"default_code": "A1"}, "qty": 7}]
  }
}
```

| Mode | Lines of `records` | Other lines |
|---|---|---|
| `replace` | Created | **Deleted**. Odoo refuses it for some documents, e.g. a confirmed order |
| `add` | Created. A call sent twice adds them twice | Not changed |
| `update` | Found by their key: only the given fields change. Created when not found | Not changed |
| `delete` | Found by their key, the only fields to give. **Deleted** | Not changed |

Lists of related records (many2many), e.g. tags, have the modes `replace` and `add`. No
record is deleted, only the links.

Odoo refuses to delete the lines of some documents, e.g. a confirmed order: update their
quantity to 0 instead. To cancel a whole document, use an action.

## Actions

```
POST /vendor-a/v1/purchase-orders/confirm?vendor_ref=SO-0042
```

The body has the parameters of the action, e.g. `{"payment_date": "2026-02-01"}`. An
action without parameter needs no body.

The answer is the record after the action, or `{"result": ...}` with what the action
returns, as chosen in the profile. When Odoo needs more information from a user
in a window, or when the document does not reach the state expected by the profile,
nothing is done and the error is 400.

A long action can be done in the background with `fastapi_profile_queue`: Odoo answers at
once, and the external system reads the result later.

## Attach files

Create the record first, then send its files in a second call, as
`multipart/form-data`. The key of the record is in the address, each file is in a field
named `files`:

```
curl -X POST "https://odoo.example.com/vendor-a/v1/purchase-orders/attachments?vendor_ref=SO-0042" \
  -H "Authorization: Bearer <api_key>" \
  -F "files=@quotation.pdf" -F "files=@drawing.png"
```

```json
[
  {"id": 812, "name": "quotation.pdf", "mimetype": "application/pdf", "size": 48213},
  {"id": 813, "name": "drawing.png", "mimetype": "image/png", "size": 10254}
]
```

- Do not set the `Content-Type` header yourself: the HTTP client adds the boundary of the
  files to it.
- All the files of a call are attached, or none.
- A call can be sent again: a file with the same name and content is not attached twice.
  With another content, it is added beside the first one.
- Odoo reduces large images (more than 1920x1920 by default): `size` is the stored one.

## Callback URL

When the profile allows it, `callback_url` can be given to create or update a record:

```json
{
  "callback_url": "https://vendor-a.example.com/odoo/orders",
  "vendor": {"vat": "0105551234567"}
}
```

Odoo then sends a `POST` to this address when the record changes, once the change is saved.
The automation rules of Odoo say when, and the values to send:

```json
{"_action": "Call the external system(#12)", "_id": 42, "_model": "purchase.order", "name": "P00042", "state": "purchase"}
```

- Answer at once, with a status 2xx, then do the work: Odoo waits one second. Redirections
  are not followed.
- A call that fails is not sent again, unless `fastapi_profile_queue` is installed: also
  read the record from time to time.
- The address must be inside the one allowed by the profile, else the answer is an error
  400. Anyone can call your address: add your own secret to it, e.g. `?token=...`, or only
  use the call as a signal to read the record.
- Send `"callback_url": null` to stop the calls of a record.

## Errors

| Status | Meaning |
|---|---|
| 400 | Refused by Odoo: lookup without match, business rule, empty file |
| 401 | Missing or invalid API key |
| 403 | The user of the profile does not have the access rights |
| 404 | No record with this key, or wrong address |
| 409 | A record with this key exists (create), or several ones (update, attachments, action) |
| 413 | The files are too large |
| 422 | The call does not follow the documentation, `detail` gives the wrong values |

Calls are stored in *FastAPI > API Logs*, the failed ones included, except the ones
without a valid API key. Only system administrators see them: they hold values that other
users may not be allowed to read. For the files, they only have their names and sizes. Old
logs are deleted after the number of days given in the profile, 30 by default.

## Moving from `usability_webhooks`

| `usability_webhooks` | API profile |
|---|---|
| `create_data` | `POST /<resource>` |
| `update_data` | `PATCH /<resource>?<key>` |
| `create_update_data` | `PUT /<resource>` |
| `search_data` | `GET /<resource>` |
| `call_function` | `POST /<resource>/<action>?<key>` |
| `attachment_ids` in the values | `POST /<resource>/attachments?<key>` |
| `result_field`, `search_field` | Fields with *Read*, at any depth |
| `auto_create` | *Create if Missing* on the field |
| `callback_url` | `callback_url`, with *Allowed Callback URL* |
| Outbound Webhook Rules | Automation rules of Odoo, *Send Webhook Notification* |
| `queue_job`, `run_queue` | The header `Prefer: respond-async`, with `fastapi_profile_queue` |

The model, the fields, the methods and the context are chosen in the profile, not by the
caller. A call changes one record: the key must match only one. The conditions of a search
are the filters above, a fixed condition goes in *Record Domain*.
