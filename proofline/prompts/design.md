Write one short shared design that every task will be built against, so that tasks agree on names and shapes. A task must never need an endpoint, function, hook, component, type or table that no other task builds.

REQUIREMENTS:
$requirements

ANALYSIS OF THE EXISTING SYSTEM:
$analysis

FILES AND SYMBOLS IN THE REPO:
$overview

Rules:
- Reuse names that already exist in the repo (the analysis and the file list show them) exactly as written. Invent a name only for something new.
- "decisions": the choices tasks must share (where code lives, how data flows, what is out). At most 10.
- "data": the records or payloads that cross task boundaries, with their fields. At most 10.
- "interfaces": every function, endpoint, component, type or table that one task builds and another uses, with its exact signature and the file it lives in. "kind" is one of function, endpoint, component, type, table. At most 25.
- "conventions": naming, error handling, test style. At most 8.
- Keep every string under 300 characters. Leave a list empty when there is nothing to say.

Reply with ONLY this JSON, nothing else:
{"decisions":["..."],"data":[{"name":"...","shape":"..."}],"interfaces":[{"name":"...","kind":"function","signature":"...","file":"..."}],"conventions":["..."]}
