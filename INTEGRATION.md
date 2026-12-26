# Weeks 7-10 drop-in (v2): prepare -> train -> push

v2 matches the ingestion server's real bulk DTO and was verified against the repo's actual
db.py / http.py / cli.py: 50 tests pass (pandas 3.0 and 2.2), and `openrec run` was exercised end to end
against a fake server that behaves like the NestJS one (register -> token -> delta sync -> train -> bulk push).

## 1. Copy these files (same relative paths as your repo)

    training-cli/src/openrec_cli_package/   prepare.py train.py store.py push.py ml_commands.py   (all NEW)
    training-cli/tests/                     conftest.py test_prepare.py test_train.py test_push.py test_cli_ml.py
    training-cli/scripts/                   seed_synthetic.py load_movielens.py
    docs/adr/                               adr-009-*.md adr-010-*.md

## 2. cli.py: delete the placeholder `train` and `push` commands, then add

    from openrec_cli_package.ml_commands import register        # with the other imports
    ...
    register(app, sync_fn=sync)                                  # very last line of the file

## 3. http.py: three small fixes (see the chat message for the exact snippets)

- create_or_update_env(): also set os.environ[...] for the current process
- get_token(): remove the try/except that re-raises a bare Exception
- register_user(): read passwords with getpass.getpass

## 4. Server: update the recommendation DTO / service / controller (snippets in the chat message)

## 5. Verify

    uv add numpy
    uv run pytest                                  # expect 50 passed
    uv run openrec run --project-id <uuid>         # sync -> train -> push

Wire format sent by `push` (matches RecommendationBulkDTO):
    {"recommendations": [{"projectId": "...", "userId": "...",
                          "recommendedItemIds": [{"itemId": "...", "score": 0.93}]}]}
`score` is the predicted rating normalised to 0..1.

## Notes
- `store.ensure_tables()` creates the `recommendations` and `checkpoint_logs` tables on demand (your db.py SCHEMA does not
  define them), so no change to db.py is required.
- Tiny datasets need more training than the defaults: try `--n-factors 5 --n-epochs 100`.
