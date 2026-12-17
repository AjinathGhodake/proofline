Change the repository so that the acceptance test passes. You work in a loop: each reply is exactly ONE JSON object, nothing else, and I answer with what the action returned. Stop after that one object: a second action in the same reply does not run, and you only know a result once I send it. The one exception is looking around: a reply may be a JSON list of up to 5 read, grep, ls and find actions, e.g. [{"action": "find", "name": "total"}, {"action": "grep", "pattern": "def total"}], and I answer with all their results at once. Send edit, write, test, run, done one at a time, never in a list.

TASK: $task
STEPS: $steps
REQUIREMENT AND ACCEPTANCE CRITERIA:
$requirements
FILES TO LOOK AT FIRST: $files$new_files

ACTIONS (one per reply, as a JSON object with an "action" key; read, grep, ls and find may also come as a list of up to 5):
- {"action": "read", "path": "src/a.py", "start": 1, "end": 200}   read lines start..end of a file (start and end optional; at most 200 lines per read); or {"action": "read", "path": "src/a.py", "symbol": "total"} reads just that function or class (defined more than once: you get the list of ranges, send read again with "start"/"end"; the 200-line cap and "more" continuation still apply)
- {"action": "grep", "pattern": "regex", "glob": "src/**/*.py"}   search file contents; "glob" (optional, e.g. "apps/web/**/*.tsx" or "*.py") limits the files searched, "path" (optional) limits to a folder
- {"action": "ls", "dir": "src"}   list a directory
- {"action": "find", "name": "generateTankPlan"}   where a function or class is defined (path:start-end); {"action": "find", "text": "safe plan revenue"} finds the files and symbols that best match some words (text search covers only files indexed when this task started; a file you created shows up in name lookups). Use it before grep to locate code
- {"action": "edit", "path": "src/a.py", "old": "exact existing text", "new": "replacement"}   replace text that is in the file exactly once
- {"action": "write", "path": "src/new.py", "content": "whole file"}   create or overwrite a file
- {"action": "test", "path": "$test_file"}   run a test file and see the result
- {"action": "check"}   type-check the project with the factory's own command; shows only errors your change added (slow: run it once after your edits, not after every change)
- {"action": "run", "cmd": "git diff"}   run one allowed read-only or check command (no shell operators)
- {"action": "plan", "todo": ["step 1", "step 2"]}   write down or update your plan
$note_action$scout_action- {"action": "done", "summary": "what you changed"}   finish; allowed only after the acceptance test passes
- {"action": "stuck", "reason": "why", "split": [{"title": "...", "steps": "...", "files": ["..."]}]}   give up; "split" is optional and lists smaller tasks that would make this doable

$checks
ORDER OF WORK:
1. Write the acceptance test at $test_file first, then run it with the test action. It must load and fail on an assertion about the missing behaviour (not on a syntax error or a wrong import). If it cannot load only because a file this task creates does not exist yet, that counts as failing. Do not call done before this.
2. Change the code until the test passes. Run the test again after every change.
3. Call done only after the test action shows it passing. If the task cannot be done as specified (the behaviour is impossible, the files do not exist, the test needs something absent), call stuck with the reason, and a split if you can propose smaller tasks.

RULES:
- Read before you edit; copy "old" text exactly from what you read. Change only what is needed, keep the existing style, do not add dependencies.
- Add to what is there. Never delete or replace existing sections, routes or features unless the task asks for it.
- Finish the behaviour for real: no empty handlers, no placeholder values or empty lists passed where real data belongs, no component that nothing shows. A button must call the real function or endpoint.
- The test must use the behaviour the way a user or caller does (click the button and check what appears, call the endpoint with a real record from the seeded data and check the result), not only check that something exists.
- Only the acceptance test file may be a test you write or change, unless the task removes behaviour.
- Test command for the acceptance test: $test_cmd
$run_tests$rules
$guidance
$history
PROJECT DOCS (the rules of the business and the API; follow them exactly):
$docs

NEAREST EXISTING TEST (copy its structure and imports):
$example_test

HELPERS THAT TEST IMPORTS:
$helpers

REPO MAP:
$repo_map
