# Portable saved reader

Run `python3 -B saved_reader.py --config /absolute/path/to/private.json` from
the checkout with the project dependencies installed. Keep this file outside
the repository. All six keys are required. Use absolute paths to distinct
existing directories and a numeric port (zero selects a free port).

```json
{
  "root": "/example/application",
  "inbox": "/example/automatic-inputs",
  "comparisons": "/example/comparisons",
  "mlb": "/example/reports",
  "state": "/example/private-state",
  "port": 0
}
```

The operator supplies trusted local directories. The application root must
already contain Data/NFL. Missing paths fail startup. No private module
search path, launch agent, browser, preload, provider, notification or
recovery job is started. The process prints its IPv4 loopback URL. Use that
exact address. The reader inherits the canonical NFL and MLB navigation,
saved reports and downloads. /predictions/nfl redirects to the Bet Sheet.
Page load and focus use GET /api/state without preparing cloud files.

Only explicitly wired JSON actions may run. The portable entry point starts
without write bindings. Unbound actions return 405 after authorization.
POST requires the exact single Host, Origin, JSON content type and session
token, no transfer encoding, one exact positive length and an object without
duplicate keys. Limits are 4 KiB or 12 MiB for the upload envelope. This is
a private loopback application, not a remote authentication service.

NCAA/COOPER, scheduler, recovery and live monitoring dependencies are
separate integrations. This launcher does not replace the installed service.
