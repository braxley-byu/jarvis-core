---
name: notes-to-tasks
description: Turning class, lecture or meeting notes (typed, a photo, a PDF, a transcript) into tasks and reminders
---
For a meeting or class recorded in Debrief, use its own tools instead (see the meeting-notes skill): debrief_get for
the notes, debrief_actions for the to-dos and debrief_action_to_task to put them in his task list.

1. Get the notes: the text he sent, analyze_image for a photo of a whiteboard or page, read_document for a PDF.
2. Pull out what someone has to do: assignments, things to study, follow-ups, promises he made, dates mentioned.
   Note who owns each one. Ignore discussion that doesn't lead to an action.
3. Give each a due date only if the notes or Canvas say one (check canvas_upcoming for class items); don't make
   dates up. Mark anything urgent.
4. Show him the list first, short, grouped by class or person, with any decisions and open questions at the end.
5. When he says go (or asked for it in the first place): task_add each, reminders_add for the ones with a time, and
   school items into the School app (school_* tools) so they show up in his study sessions.
6. If the notes are worth keeping, note_add a clean version with the date.

Adapted from meeting-notes and todo-from-notes (OpenUltron / OpenJarvis, Apache-2.0).
