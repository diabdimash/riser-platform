# Riser Inspection System

Riser joints are photographed offshore with their condition painted onto
them in inspector shorthand. This system reads those photos, interprets the
notation, and produces the inspection spreadsheets — and uploads them to
Merit.

## Language

### Identity

**Joint**:
One riser joint — the physical unit that gets inspected, and the unit of
output. Photographed from several angles; produces up to three sheets.
_Avoid_: pipe, section, tube

**Short number**:
The identifier painted on a joint. Names the joint's output folder and
appears in every generated filename. This is the number an inspector
writes on steel, and the number the vision model reads back off a photo.
_Avoid_: joint id, joint number

**Photo type**:
Which face of the joint a photo shows: BOX, PIN, RH BOX or RH PIN. Read off
the paint by the vision model, never from the filename. Each belongs to one
**Side**.
_Avoid_: angle, view

**Side**:
The box side (its BOX and RH BOX photos) or the pin side (PIN and RH PIN).
Each side ends on its own sheet, built once both of its photos are read; the
main tube sheet needs the RH photo of both sides, and approval needs every
sheet (ADR-0018). One side is often inspected days before the other, so one
side done is normal; half a side is not: a photo is missing or was misread.
_Avoid_: end, half

**Serial number**:
The manufacturer's full identifier for a joint, held in the project's
joint dictionary and used to match the joint in Merit. Because serials are
long, writing the short number in a sheet's serial field is accepted
practice — so that field usually carries a short number, not a serial.
_Avoid_: serial no, part number

### People and projects

**Project**:
A body of inspection work with its own joints, configuration and output —
typically one rig or one client campaign. Joints belong to exactly one
project.
_Avoid_: job, campaign, site

**Inspector**:
The person who assessed a joint and painted their initials on it. A
property of the steel, recorded in the photo.
_Avoid_: user, operator, surveyor

**Operator**:
The person using the system — reviewing findings, approving sheets,
uploading. A different role from **Inspector**, though usually the same
people: an inspector marks the joint offshore, an operator accepts the
digital record. Both are recorded, because "who assessed it" and "who
approved the record" are different questions.
_Avoid_: user, reviewer, inspector

**Role**:
What an **Operator** may do in one project. Held per project, so the same
person can review on one rig and only edit on another. Each includes the ones
before it:
**Viewer** sees everything and changes nothing; **Editor** claims joints and
corrects findings; **Reviewer** approves and uploads to Merit; **Project
admin** sets the project up and decides who holds which role. Separately, a
**System admin** creates projects. *Editor*, never *operator*, for the role
that corrects findings: every role is held by an operator.
_Avoid_: permission level, user type, operator (as a role name)

**Approval**:
Acceptance of a joint's sheets exactly as they were reviewed, named by
content hash — so a sheet regenerated while someone was looking at it is
not approved by accident. Approval is permission to upload to Merit; the
upload itself is mechanical. Given by an operator in an **Assisted**
project, or by the system for clean joints in an **Autonomous** one.
_Avoid_: sign-off, acceptance, review (review is looking; approval is deciding)

**Claim**:
An operator's declaration that they are working a given joint, so two
people don't process the same one. Advisory, not a lock.
_Avoid_: lock, reservation, assignment

**Audit trail**:
The permanent record of how a joint's inspection record came to look the
way it does: what the vision model first reported, every subsequent change
and who made it, and exactly what was sent to Merit. Append-only — entries
are never edited or removed.
_Avoid_: history, log, trace

### Autonomy

How much a project's work the system completes without a person. Set per
project, because a new rig and a well-understood one warrant different
levels of trust.

**Assisted**:
The system extracts and produces draft sheets on its own; an operator
reviews and approves before anything reaches Merit. The default.
_Avoid_: semi-automatic, manual

**Autonomous**:
Clean joints go all the way to Merit untouched; only joints carrying
warnings are queued for an operator. Earned per project by evidence, not
assumed.
_Avoid_: automatic, unattended, full-auto

### The two models

These are unrelated things that share a word. Always qualify which.

**Riser model**:
The joint type being inspected — HMF, FT-H, MR6. Determines the notation
vocabulary, the sheet layout, and how clauses route to cells.
_Avoid_: bare "model", riser type, joint model

**Vision model**:
The multimodal model that reads a photo. Every riser model's photos go to
the same vision model; only the instructions differ.
_Avoid_: bare "model", the AI, LLM

### Inspection

**Finding**:
One observation about a single component of a joint. Its condition is the
worst of its clauses'.
_Avoid_: defect, issue, observation

**Damage clause**:
One statement within a finding: what the damage is, where on the component
it sits, and how bad. A finding can hold several.
_Avoid_: damage, defect entry

**Component**:
A named part of a joint that is rated separately — main tube, choke line,
kill line, and so on.
_Avoid_: part, item, element

**Folded component**:
A component whose findings are recorded on another component's row rather
than on one of its own. Folding is a reporting convention and implies
nothing about the physical part: the seal sub can be removed from the main
tube and the flange is a separate part, yet both are folded onto the main
tube. The lifting tool profile is folded too, but keeps its own fields and
the positions the inspector marked; the flange and seal sub collapse to a
single position.
_Avoid_: pseudo-component, sub-component

**Riser hardware**:
The name of a *group* of components — threaded inserts, spirolox,
anti-rotation key, thrust collar, locking collar. Not itself a component,
so its members are not folded into it; they belong to it. Shown on a side
sheet as one summary row covering the whole group.
_Avoid_: RH component, riser hardware component

**Condition**:
The severity rating carried by a clause, from none through to fail. A
finding's and a photo's condition are derived from clauses, never recorded
independently.
_Avoid_: severity, grade, score

**Missing**:
A component that belongs on this joint but is not on it — it came off or
was removed. A defect, and rated at the top of the scale.
_Avoid_: absent, not installed, gone

**Not installed**:
A component this joint was never built with, because of its design. Not a
defect and carries no rating at all — distinct from **Missing**, which is
one.
_Avoid_: missing, absent, N/A

**Not inspected**:
A component the inspector marked nothing about, so nothing is known about
it. Rated at the top of the scale so that silence never reads as
acceptable; it is a prompt to go and look, not a defect.
_Avoid_: unknown, unrated, skipped

### Output

**Extraction**:
What the vision model produced for one photo, once interpreted: the joint's
short number, RFID presence, photo type, inspector signature, and findings.
_Avoid_: result, parse, reading

**Fill**:
The mapping from a joint's findings onto specific spreadsheet cells, before
anything is written to disk.
_Avoid_: cell map, output data

**Sheet**:
One generated spreadsheet for a joint. A joint yields up to three.
_Avoid_: report, workbook, file

**Replaced photo**:
A photo whose Drive file got new content after its findings were made, so the
findings describe the photo that was there before. Approval and upload wait
until it is read again or a person keeps the findings for the new photo; an
approval given before the change no longer counts. Every version of the
findings records the Drive content it describes.
_Avoid_: stale photo, outdated photo

**Set-aside photo**:
A photo of a type another photo of the same joint was chosen for. When two
photos are read as one type, a person chooses the one that counts; the other
stays in Drive and on the record, and is left out of the findings, the sheets
and reading. Either can be chosen instead later.
_Avoid_: duplicate, discarded photo, deleted photo

**Loose photo**:
A photo in the project's own Drive folder rather than in a joint's folder. It
belongs to no joint, so it is not read; the dashboard names it so someone
moves it.
_Avoid_: orphan, stray

### Joints and their folders

A joint is its Drive folder: the folder's name is the joint's short number,
and its id is how the joint knows the folder when the name changes.

**Folder gone**:
A joint whose folder is no longer in the project's folder: deleted, in the
trash, moved away, or renamed to be skipped. The joint keeps its record and
is flagged; the folder coming back clears it.
_Avoid_: missing joint (**Missing** is a component's condition)

**Removed joint**:
A joint a project admin took out of the project after its folder was removed
on purpose. Out of the dashboard, the counts, reading and Merit; not deleted,
since its audit trail cannot be rebuilt from Drive (ADR-0008). Its own folder
coming back brings it back. Its number is free: a new folder of that name is
a new joint.
_Avoid_: deleted joint, archived joint

**Held rename**:
A joint folder renamed in Drive that the joint did not follow, waiting for a
person: the joint is already in Merit under its number, or the new number is
another joint's. A rename that goes through moves the serial and the sheets
to the new number.
_Avoid_: failed rename

**Flag**:
Something about a joint a person should hear about: its folder gone, more
than one folder with its number, two photos read as one type, half a side, a
held rename, sheets showing an old number, a photo whose type was not found.
Decided once, for every page.
_Avoid_: warning (a warning is the vision model's, on a finding), issue

**Notice**:
A change to a joint a person has not seen: an audit-trail entry of a kind
they hear about (a change Drive made, Merit refusing an upload), made after
they joined the project and numbered after the last entry a page showed them
on the joint. Shown on the bell until they open the joint or mark all seen;
the audit trail keeps it either way. Each photo that arrives or goes has its
own entry; those that came together are said together ("4 new photos").
_Avoid_: notification, alert (an **Alert** is a condition 4 or 5 finding)

**Alert**:
A finding at condition 4 (re-inspect) or 5 (replace) in a joint's current
findings: what a person must hear about.

**Daily report**:
The project's state as an Excel workbook (a summary with the alerts, and a
row per joint), filed in its Drive folder at 18:00 project time and on
request. Project time is the project's report time zone, by default UTC−5,
the convention Merit dates inspections by.
_Avoid_: export, summary

## Areas of the system

The code is organised by these (ADR-0016). Each term above belongs to one.

**Inspection record**:
A joint, its photos, their extractions and corrections, and the sheets built
from them — versioned, never overwritten. The core of the system.

**Merit**:
Approval and upload: the gate a person stands behind (ADR-0009). Merit's own
vocabulary stays in its adapter (ADR-0002).

**Drive sync**:
Keeping the inspection record in step with the photos in Drive (ADR-0007).

**Reports**:
What the inspection has found, for people outside the platform: the
condition 4 and 5 alerts, and the daily report.

**Single test mode**:
Reading up to four photos to see what the system makes of them, without an
inspection record: nothing is saved to the project or its audit trail, and
nothing reaches Merit. Only the vision-model spend is kept, against whoever
ran it.
_Avoid_: sandbox, trial, demo

**Projects and access**:
Projects, their settings and their members; who is asking, and what their
role lets them do.
