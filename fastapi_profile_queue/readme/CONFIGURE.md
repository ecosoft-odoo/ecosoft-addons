Only the job runner is needed, see the documentation of `queue_job`. For example, in the
configuration file of Odoo:

```ini
[options]
workers = 4
server_wide_modules = base,rpc,web,queue_job

[queue_job]
channels = root:2
```

Without access to this file, e.g. on Odoo.sh, install `queue_job_cron_jobrunner` instead.

The calls to the external systems are in the channel `root.fastapi_profile_callback`, the
calls from them in `root.fastapi_profile_call`. To keep room for the other jobs, limit the
ones done at the same time:
`channels = root:4,root.fastapi_profile_callback:1,root.fastapi_profile_call:2`.

In *Job Queue > Queue > Job Functions*:

- `<fastapi.profile.callback>._call_job`, and `_send_result_job` for the results: change
  *Retry Pattern* to choose when a call is sent again.
- `<fastapi.profile.resource>._call_job`: tick *Allow Commit* when a method used as an
  action commits its work itself, else the job fails.

To send the result of the calls done in the background to the external system, tick *Send
Job Results* in the resource of the profile, below *Allowed Callback URL*. No automation rule
is needed.

The jobs keep the values sent and received, and the managers of the job queue can read them.
The jobs done or cancelled are deleted after 30 days, see the *Removal Interval* of both
channels.
