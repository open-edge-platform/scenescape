# Steps to Run

From the repo root:

```bash
make setup-pytest
tests/.venv/bin/pytest tests/sscape_tests/scenescape/ -v
```

# Expected Results

All tests should pass. In the JUnit XML they are all reported under the test name "NEX-T10450".
