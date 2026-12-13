Plan the work to implement these requirements in the existing codebase.

REQUIREMENTS:
$requirements
$extra
CODEBASE MAP (path: symbols):
$map

TESTS: framework = $framework. Existing test files: $test_examples

Rules:
- Each task delivers ONE behaviour of one requirement and changes 1 to 3 source files.
- "files" must be paths that exist in the map. Files to create go in "new_files".
- "test_file" is where the task's automated test goes: an existing test file, or a new one next to similar tests.
- "steps": 1-3 short, concrete sentences naming the functions/classes/endpoints to add or change.
- Together the tasks must make every requirement work from end to end. Follow each one from the screen to the data and back: the control, the page that shows it, the endpoint it calls, the function that computes the result, and where that function gets its input. If any link is missing from the codebase, a task must add it.
- If existing code only chooses, checks or displays something (for example picks the best of the options it is given), a task must build what it needs from the real records.
- The task that adds a component or an endpoint's caller must also connect it: list the existing page in "files".
- Never plan to replace an existing page or section, only to add to it.
- Order tasks so a task only depends on earlier ones ("depends_on" lists earlier task numbers). At most $max_tasks tasks.

Reply with ONLY this JSON, nothing else:
{"tasks":[{"title":"...","requirements":["R1"],"files":["path"],"new_files":[],"test_file":"path","steps":"...","depends_on":[]}]}
