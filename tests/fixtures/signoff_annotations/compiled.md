## Line annotations

### Note on test-utils/a.py:1 (new)

```diff
+from helpers import make_run
```

```text
Keep this helper outside tests/.
```

### Note on 验收-报告.md:2-3 (new)

```diff
+## 结论
+全部通过
```

```text
报告里要写明跑了哪些命令。
```

### Note on src/vibebaton/handoff.py:120-124 (new)

```diff
+    wt_path = takeover_worktree_path(repo, root, run_id, milestone_id)
+    return wt_path
```

```text
这里要先校验路径在工作树根目录之内。
```

### Note on tests/test_handoff.py:8 (new)

```diff
+    self.assertTrue(path.exists())
```

````text
Before merging, make sure of this:
## Verification & Acceptance Criteria
- the retry stays bounded
- the log names the run
```bash
python -m unittest tests.test_extra
npm test
```
1. Run the new check.
2. Compare the output.
````

### Note on docs/guide.md:3 (old)

````diff
-Use ```bash fences.
````

```text
Keep the `bash` hint.
```