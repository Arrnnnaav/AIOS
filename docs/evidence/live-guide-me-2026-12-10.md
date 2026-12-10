# Live Guide me trials, 10 December 2026

Windows 11, real apps, real models (planning: the accounts configured on this
PC; choosing: Jev). Copied by the agent from its runner's output; the raw
lines stay local (.tmp/live-*.jsonl). The expected control of each step was
written before each run. A pointer counts as right when it is on that control.

**Who clicked:** no person. When a pointer was right, the runner did that step
on the same control through UI Automation and pressed Done where Orbyn did not
see the step complete itself. So this measures pointing, not a person's use.

| Round | Runs | Pointers right | Reached the goal |
|---|---|---|---|
| Before fixes: Calculator (2), Explorer | 3 | 3 of 3 shown | Calculator sum ended at step 1 with no pointer; Calculator mode was done but reported "blocked"; Explorer was cut short by the runner |
| After all fixes, the tasks used to find them: Edge, Chrome, Paint, Explorer, System Information, Calculator | 11 | 23 of 24 | 10 of 10 checked; Explorer not checked |
| New tasks, desktop apps, first try | 5 | 12 of 12 | 3 of 3 checked; 2 not checked |
| New tasks, web, first try | 2 | none shown | 0: other trial windows covered the page |
| Web again, nothing covering the page | 6 | 10 of 10 | 4 of 4 checked; 2 not checked |

The one wrong pointer: "the Size option in the Sort menu" pointed at the Size
column header. Windows 11 keeps Size under Sort, More, so the plan was wrong.

Found and fixed:
1. The plan began by opening an app that was already open, and Guide me ended
   there. The planner is now told the apps are open.
2. A step whose control could not be found ended the run, even when the person
   had just done it. Guide me now shows no pointer, says so and waits for Done.
   Do it for me still stops.
3. No web page control was seen in a newly opened Chrome or Edge window (0 of
   2 runs): Chromium shows its page only after a point on it is looked up. The
   observer now looks one up, only where that window is itself in front.
4. After opening Paint's File menu, File was pointed at again in 3 of 4 runs;
   0 of 3 after the fix.

Mutations: 7 of 7 killed (session output). Lanes at this change: hermetic
1691, interactive 48, hung window 4, overlay 16 of 16 (its first try was
refused because a window covered the screen).

Not run: Do it for me (the owner approves each plan); a person clicking;
Notepad (it reopened the owner's own tabs, so the trial skipped it); web pages
beyond two small local ones; Office.
