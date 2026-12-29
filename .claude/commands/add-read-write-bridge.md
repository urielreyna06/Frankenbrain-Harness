Read `CLAUDE.md` first.

Task:
Implement or improve the safe Python bridge to the Obsidian vault.

Requirements:
- support read
- support write
- protect vault boundary
- add tests
- run verification commands
- keep changes minimal and readable

Rules:
1. Work inside the Python repo first.
2. Do not modify `.venv/`.
3. Before editing files, show:
   - plan
   - files to edit
   - verification commands
4. Prefer small functions and explicit path validation.
5. If tests are missing, add the minimum valuable ones first.
