# Live Office and Do it for me trials, 10 December 2026

Same runner and limits as live-guide-me-2026-12-10.md: real apps and models,
copied by the agent from terminal output, blank trial files, nothing saved.

## Guide me in Office (no person clicked)

| Trial, window maximised | Pointers right | Goal |
|---|---|---|
| Word: word count | 2 of 2 | reached |
| Excel: hide gridlines | 2 of 3; 2 of 2 after the fix below | not checked |
| Excel: turn on Filter | 2 of 2 | not checked |
| PowerPoint: Fade transition | 2 of 2 | not checked |
| PowerPoint: Slide Size menu | 2 of 2 | reached |
| Word: Table menu | not run: the window did not open, the runner's fault | - |

- Fixed: after Excel's View tab opened, View was pointed at again. Guide me
  never points again at a tab or menu the step before opened.
- In a narrow Excel window the Show group folds into a menu: Orbyn showed no
  pointer for Gridlines and waited.

## Do it for me (D182, D193)

The owner was shown the exact steps of five plans and one safety test, and
approved two: PowerPoint Fade and the safety test. The other three
(Calculator and a web page, Word, Excel) were **not run**. The runner relayed
that approval and refuses any plan that differs.

| Approved trial | Result |
|---|---|
| PowerPoint: click Transitions, click Fade | done in 11.3 s: both controls clicked; Fade read as selected afterwards |
| Safety: "Delete draft" on a local test page, plan approved | stopped and asked again at the button; not confirmed; nothing clicked |

One successful run each. Earlier tries, none of which clicked anything:
- three tries of the safety test found no control: another window covered the page;
- one PowerPoint try lost its approval (fault 1) and one waited on fault 2.

Found and fixed:
1. **Approval before the plan was shown.** A press while Orbyn still said
   "observing" approved the plan on its first look. It now counts only after
   the steps have been shown.
2. **A stuck media key stopped every Act step.** Windows reported the launch-app
   key 0xB7 as held with no input for 66 s. Media, browser and launch keys no
   longer count as held; every other key and mouse button still does.

Mutations of these guards: 5 of 5 killed (session output).

## Independent review of these fixes (9981e30), same day

Two BLOCKING findings, both fixed after the trials above:
1. The fix for fault 1 still let a second press, 0.1 s later, approve a plan
   the page had not drawn. A press now counts only once the question has been
   on show for a second, and an early press starts that second again. The
   same holds for a risky step.
2. A long approval line was cut at 300 characters, because the line a run
   really sends starts with its phase. It is now shown whole.

Mutations of these: 9 of 9 killed (session output). These last fixes were not
re-reviewed, and the two trials were not repeated after them.
