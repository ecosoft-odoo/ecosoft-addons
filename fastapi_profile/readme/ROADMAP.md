- A callback is called once, during one second at most, and it is not signed. Install
  `fastapi_profile_queue` to wait longer and send it again.
- *Record Domain* is not checked on the values written by the external system.
- Attachments can be added, not listed nor downloaded.
- One call writes one record.
- *API Logs* could be replaced by a module of `rest-framework` for the logs of `fastapi`,
  once there is one in this version.
- Workarounds to remove once they are fixed in their own project:
  - `endpoint_route_handler`: `_handle_registry_sync_post_commit` uses the cursor of the
    request, closed by Odoo 20 before the post-commit hooks.
  - `fastapi`: the dispatcher does not set the default environment of the transaction.
  - `fastapi`: one app is kept for each path called, even when it does not exist. The ones
    of a profile share their router, see `_get_profile_router`.
  - `a2wsgi`: an exception raised right after the body of the call is read may be lost.
    Without the ones of `ProfileRoute`, these calls would sometimes get an error 500.
