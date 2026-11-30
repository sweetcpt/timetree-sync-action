# Public TimeTree sync

The separate public-calendar workflow leaves the original private-calendar sync
unchanged. It fetches each configured public calendar independently; one source
failure is reported but does not stop other sources. It never deletes events.

Each source maps to a dedicated Google secondary calendar through the repository
secret `PUBLIC_GOOGLE_CALENDAR_IDS`, a JSON object mapping source codes to target
calendar IDs. The Google service account has limited write access to those
calendars. The workflow obtains short-lived credentials using GitHub OIDC and a
Google workload identity provider limited to this repository and its main branch;
no long-lived private key is stored in GitHub or the repository.

Stable event IDs support repeated runs. TimeTree recurrence rules are preserved;
timed recurrence end dates use the source's UTC end timestamp. No deletion is
performed based on a missing event, an empty response, or a failed fetch.
Run `python src/public_sync.py --check` to validate feeds without writing.

The workflow is scheduled hourly and also supports manual dispatch. GitHub may
delay scheduled jobs. Test results and a successful API response do not replace
an end-to-end check of each calendar and repeated runs.
