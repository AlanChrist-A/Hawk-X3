"""test_core_is_pure.py - the ledger's money rules may not touch a database, HTTP or Kafka.

Why it matters: core/ decides who owes what. While it uses plain Java only, every rule can be tested without a server.
"""

import re
from pathlib import Path

# The folder with the pure business rules.
CORE = Path(__file__).parents[1] / "ledger/src/main/java/com/hawkx3/ledger/core"
OUTSIDE = r"org\.|jakarta\.|javax\.|java\.sql|java\.net|com\.(?!hawkx3\.ledger\.core\.)"  # Everything core/ must not use.


# Finds every import or full name that is not plain Java or our own core package.
def outside_use(code: str) -> list[str]:
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", code, flags=re.S)  # Comments may name anything.
    code = re.sub(r"^\s*package [^;]+;", "", code, flags=re.M)
    return re.findall(rf"(?<![\w.])(?:{OUTSIDE})[\w.]*", code)


# The rules in core/ must not know Spring, SQL or HTTP. That keeps them easy to test and easy to reason about.
def test_core_uses_plain_java_only():
    files = list(CORE.glob("**/*.java"))
    assert files, "core/ has moved: this test would check nothing"
    # One entry per file that breaks the rule. The result must be empty.
    assert {f.name: bad for f in files if (bad := outside_use(f.read_text(encoding="utf-8")))} == {}


# A test of the test: feed it bad code and check that it really complains.
def test_the_check_can_fail():
    assert outside_use("import org.springframework.jdbc.core.JdbcClient;")
    assert outside_use("var c = java.sql.DriverManager.getConnection(url);")
    assert outside_use("import com.hawkx3.ledger.repository.PaymentRepository;")
