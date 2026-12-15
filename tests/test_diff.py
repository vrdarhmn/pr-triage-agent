from pr_triage.diff import parse_unified_diff
from tests.conftest import case_diff

DIFF = """\
diff --git a/app/main.py b/app/main.py
index 111..222 100644
--- a/app/main.py
+++ b/app/main.py
@@ -1,4 +1,5 @@
 import os
-x = 1
+x = 2
+y = 3
 
 def f():
@@ -10,2 +11,3 @@ def g():
     pass
+    return None
 # end
diff --git a/new.txt b/new.txt
new file mode 100644
--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+hello
+--- not a header
diff --git a/old.py b/old.py
deleted file mode 100644
--- a/old.py
+++ /dev/null
@@ -1 +0,0 @@
-print(1)
diff --git a/a.py b/b.py
similarity index 90%
rename from a.py
rename to b.py
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
"""


def test_counts_and_line_numbers():
    p = parse_unified_diff(DIFF)
    main = p.get("app/main.py")
    assert main is not None
    assert (main.additions, main.deletions) == (3, 1)
    assert main.added == {2: "x = 2", 3: "y = 3", 12: "    return None"}
    assert main.commentable(1) and main.commentable(2) and main.commentable(11)
    assert not main.commentable(8)


def test_file_statuses():
    p = parse_unified_diff(DIFF)
    assert p.get("new.txt").status == "added"
    assert p.get("new.txt").added[2] == "--- not a header"
    assert p.get("old.py").status == "deleted"
    assert p.get("b.py").status == "renamed"
    assert p.get("logo.png").binary
    assert p.additions == 5 and p.deletions == 2


def test_real_case_diff():
    p = parse_unified_diff(case_diff("sql-injection"))
    [f] = p.files
    assert f.path == "shopcart/db.py"
    assert any("WHERE email = '{email.lower()}'" in t for t in f.added.values())


def test_empty_diff():
    assert parse_unified_diff("").files == []
