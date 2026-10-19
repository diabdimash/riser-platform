# The config file in Drive is the joint dictionary

Each project's serial numbers come from its config file: the spreadsheet in
the project's Drive folder whose name ends in `_config.xlsx`, laid out as the
desktop app wrote it. The system checks it whenever the project is used, and
there is no other way to load serials from the pages.

## Why the file, and why checked so often

Teams already keep this file beside the joint folders and edit it there; the
desktop app read it every time a project was opened. An upload screen would
make the platform's copy a second dictionary that drifts from the one people
maintain, and a wrong serial sends an inspection to the wrong riser in Merit.

So it is checked when the dashboard, a joint or Settings opens, on every
hourly pass, when a project is created, and immediately before every Merit
upload. A check lists the project folder (one Drive request) and downloads
the file only when Drive reports a new version. The parsed dictionary is
stored (`project_config`), so a joint whose folder appears later gets its
serial on the next check without the file being fetched again.

Pages check at most once a minute per project: opening joint after joint
would otherwise ask Drive the same question each time, about a file that
changes a few times a project. An upload, the hourly pass, project creation
and "Read again now" always check. Checks of one project do not overlap
within a process, so two pages opening together record a change once.

A later improvement, once the service is hosted: Drive can notify it of a
change (`changes.watch`), which would make updates immediate with no checks
at all. It needs a public address and channels renewed weekly, so it waits.

## What is applied, and what is not

- **Serials** are applied to joints that exist, matched the way a painted
  number is ("PAR 117" is PAR-117). No joint is created from the file: a joint
  arrives with its Drive folder. Every change is audited, by the system.
- **The Merit site** is taken from the file only by a project that has none.
  A different site is shown to a project admin, never switched to: the site
  decides where client-visible inspections are created.
- **A file that cannot be used** (unreadable, for another riser model, two
  config files in the folder, removed) is reported; the last good dictionary
  stays in force. Excel's lock file (`~$…`) is not a second config file.

The API's `PUT /serials` remains for machine use; the next check brings any
joint it changed back into line with the file.
