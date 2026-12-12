# Super Admin QA

Tested on the local Compose stack on December 12, 2026. The console is available at `/platform-admin` after operator credentials are configured.

| Scenario | Evidence |
| --- | --- |
| Dedicated sign-in | Disabled until configured. A wrong password fails. A valid operator receives a 15-minute Redis session. |
| Auth boundary | Tenant-owner tokens cannot use the platform registry. Platform tokens cannot use tenant APIs. |
| Registry | Returns pharmacy name, code, registration date and status. Search, status filters and pagination are available. |
| Suspend | Requires a reason. Suspension causes an existing tenant session and new sign-in for that pharmacy to receive HTTP 401. A second pharmacy remains accessible. |
| Reactivate | Requires a reason and restores authenticated access. |
| Audit | Each real transition records the actor type, reason, and before and after status. Repeating the same state creates no duplicate transition entry. |
| Sign out | Revokes the platform session. Reusing its token receives HTTP 401. |

The final live backend suite passed **33 tests** with warnings treated as errors. TypeScript and Vite passed the build. All seven browser checks passed. Alembic reported no new upgrade operations. The implementation uses the existing tenant status column and audit table.

The browser recording used temporary credentials and a disposable pharmacy. The QA fixture and configuration were removed after recording. The deployment supports one configured operator and does not include MFA, SSO, or platform staff account management.

- [Captioned Super Admin walkthrough](super-admin-walkthrough.webm)
- [Browser verification results](super-admin-browser-results.json)
- [Operator setup](../../README.md#super-admin-console)
