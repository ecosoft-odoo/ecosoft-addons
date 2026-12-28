Open a REST API to an external system by configuration only. An **API Profile**
says which models the system can use, which fields it can read, write and search,
which buttons it can run, whether it can attach files, and which keys it uses instead
of Odoo ids. The routes, the validation and the OpenAPI documentation are generated from
it, with the `fastapi` module of OCA.

- **No Odoo id nor field name to know**: a vendor is given as
  `{"vendor": {"vat": "0105551234567"}}`.
- **Closed by default**: a field, a lookup key or a query parameter that is not
  configured is refused.
- **No duplicate**: a record is not created twice with the same key, e.g. when the
  external system got no answer and sends its call again.
- **Access rights still apply**: calls run as the user of the profile. The profile
  only narrows what this user can do.
- **One API key per profile**, refused by other profiles and by the standard APIs
  of Odoo.
