# Folding and grouping are different things

Two situations in the sheet model look alike in code — several components
ending up on one row — but are different concepts, and the code should not
merge them.

**Folding** is a reporting convention: a component's findings are recorded
on *another component's* row. The lifting tool profile, flange and seal sub
all fold onto the main tube. Folding says nothing about the physical part.
The seal sub can be removed from the main tube and the flange is a separate
part outright; they are folded because inspections do not routinely take
them apart, not because they are features of the tube.

**Grouping** is a category: riser hardware is the *name of a group* of
components — threaded inserts, spirolox, anti-rotation key, thrust collar,
locking collar — and not a component in its own right. Its members are not
folded into it; they belong to it. The single row on a side sheet
summarises the group.

## Consequences

Folded components are not uniform either, which is why the code treats
them differently and should keep doing so. The lifting tool profile has its
own fields on the main tube row and keeps the positions the inspector
marked, because it runs along the tube. The flange and seal sub have no
fields of their own and collapse to a single position. Code that handles
the flange and the seal sub is legitimately near-identical; code that
handles the lifting tool profile is legitimately different. Unifying all
three would model them as one kind of thing when they are two.

The current code does not reflect this cleanly: riser hardware appears in
the component vocabulary as though it were a component, and its members are
called sub-components. That naming is misleading and worth correcting, but
the behaviour is right.
