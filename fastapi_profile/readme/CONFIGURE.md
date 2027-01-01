1. Create a user for the external system, with the access rights it needs and
   nothing more.
2. Go to *FastAPI > API Profiles* and create a profile: its root path (e.g. `/vendor-a/v1`) and its user.
3. Add the resources, one per model, then click *View* on each to choose its fields:

   | Column | Meaning |
   |---|---|
   | API Name | Name of the field in the API |
   | Lookup Keys | For many2one and many2many: fields of the related record known by the external system |
   | Read / Write / Search | What the external system can do with the field |
   | Required | Must be given to create a record. Lines need at least one line |
   | Key | Identifies one record, e.g. the document number of the external system |

   For lines (one2many), click *View* on the field to choose the fields of the lines.
   For many2one and many2many, *View* is optional: it gives other fields of the related
   record to return with its lookup keys, e.g. the phone of the vendor. These fields can
   have their own, at any depth. *Search* can be ticked on them, and on the fields of the
   lines, to find a record by its related records. Only tick the needed ones: these
   searches are slower on large tables.
4. To let the system use a button of Odoo, add it in the *Actions* tab of the
   resource: its name in the API (e.g. `confirm`) and its method (e.g.
   `button_confirm`).
5. Click *Generate API Key* and give the key to the external system. It is shown
   once. *Revoke API Keys* removes every key of the profile.

*Key* is needed by *Allow Update*, *Allow Attachments* and by the actions. There are two kinds of keys, a
resource can have both:

- *Write* is ticked: the key of the external system, e.g. its document number. A
  second record with the same key is refused, also when the first one is cancelled or
  archived. Tick *Required* as well: a record created without key is not protected.
  The key does not change once the record is created.
- *Write* is not ticked: the key given by Odoo, e.g. the order number.

With several key fields of the same kind, the key is their combination, e.g. the
vendor and its bill number: a call must give all of them. The `id` is enough alone.

The fields of the lines have a *Key* too, it gives one line of the document. It is
needed to update or delete some lines without replacing all of them. The `id` of the
line is the safest one, with *Read* ticked for the external system to know it. The
product also works when it is given once per document.

With *Allow Create*, *Allow Update* and a key of the external system, the profile also has
a call that creates the record, or updates the one with the same key.

New records have the same company as on screen: a vendor or a product is shared between
the companies, an order is in the company of the user of the profile. Add the field
*Company* with *Write* for the external system to choose it.

*Create if Missing*, on a many2one or many2many with *Write* (click *View*), creates the
related record when no record matches the lookup keys. Tick *Write* on its fields that the
external system gives for that, and *Required* on the ones it must give. A record that
exists is used as it is, its values do not change. The user of the profile needs the right
to create it.

An action does what the button does, without its confirmation message, and also when
the button is hidden on the form: only add the ones the system needs.

- *Context* is given to the method and cannot be changed by the external system. It
  can answer in advance a question asked in a window: with
  `{'skip_backorder': True}`, `button_validate` creates the back order of a receipt.
  To offer several answers, add the same method with several names.
- *Success Condition* is the state of the document once the action is done, e.g.
  *Status = Posted*. When the document does not match it, the call is an error and
  nothing is saved. Without condition, the call is an error when Odoo opens a window.
  Set one when Odoo asks a question after the work is done (e.g. `action_post` of a
  vendor bill), or when the button may do nothing.
- *Parameters* are values sent by the external system, e.g. a payment date: click
  *View* on the action and give their name and type. The method gets them as its
  arguments with the same name, else it finds them in its context. Only the ones declared
  here are accepted, as some values of the context make Odoo skip its checks.
- *Return Result* answers what the method returns, e.g. a price or a list of values,
  instead of the record.
- A window that needs more data, e.g. to register a payment, is not supported. Write
  a method that does it, with the parameters it needs, and use it as an action:

  ```python
  def action_api_register_payment(self, payment_date):
      self.env["account.payment.register"].with_context(
          active_model="account.move", active_ids=self.ids
      ).create({"payment_date": payment_date}).action_create_payments()
  ```

*Allow Attachments* lets the external system attach files to a record, for a user of
the profile who can modify it. The PDF is shown beside the documents that have a
preview, e.g. vendor bills, but the data of an electronic invoice is not imported from
it. The size of a call is limited by the system parameter `web.max_file_upload_size`
(128 MiB by default) and by the web server in front of Odoo, e.g.
`client_max_body_size` of nginx.

To let Odoo call the external system when a record changes:

1. Give the *Allowed Callback URL* of the resource, e.g. `https://vendor-a.example.com/odoo`.
   The external system can then send a `callback_url` inside this address with each record.
   Other addresses are refused.
2. Click *When to Call* to create an automation rule, e.g. when the status is set to
   *Purchase Order*. *Add an action* proposes *Send Webhook Notification* with *To the
   Callback URL* ticked: only choose the fields to send, e.g. the document number. The
   module *Automation Rules* (`base_automation`) must be installed.
3. *Callback URLs* shows the address of each record, its last call and the error if any.

When the external system has the same address for all the records, untick *To the Callback
URL* and give this address in the action: no `callback_url` is needed.

*Record Domain* limits the records that can be found, updated, given files or used by an
action. It is not checked on the values written: use access rights to limit them.

*Public Documentation* publishes `<root path>/docs` without API key. Anyone can then
read the names configured in the profile, but no data.

Changes are online once saved. To rename or remove a field used by an external
system, duplicate the profile with a new version in its root path (`/vendor-a/v2`).

Users of the *FastAPI / Administrator* group can change the user of a profile. Only
system administrators can change resources and manage API keys.
