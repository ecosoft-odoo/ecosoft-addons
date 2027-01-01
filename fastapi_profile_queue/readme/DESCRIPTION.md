Do the calls of `fastapi_profile` in jobs of `queue_job`, in both directions. The
profiles and the automation rules do not change, only the job runner is needed.

**Calls to the external systems.** `fastapi_profile` calls the *Callback URL* of a record
once, during one second at most. An external system that is down at this moment never gets
the call. With this module, each call is a job:

- **Nothing is lost**: the job is saved with the change of the record. A call that is not
  accepted is sent again after 1, 5 and 15 minutes, then every hour for one day.
- **The users do not wait**, even when the external system is slow or down.
- **In order**: the external system gets the changes of a record one after the other.

**Calls from the external systems.** Some calls are long, e.g. to confirm a large order.
The external system can ask Odoo to do them in the background:

- **An answer at once**: the call is saved, and a job does it. The external system does not
  wait, and reads the result later, or gets it at its callback URL.
- **For each call**: with one header. Without it, the call is done as before.
- **In order**: the calls about a record are done one after the other.
- **Nothing to send again**: when Odoo refuses a call, an administrator can fix the cause
  and do it again.
