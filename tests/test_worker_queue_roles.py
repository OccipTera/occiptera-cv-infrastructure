"""The workers may extend and add queue messages, on their own work and poison queues and nowhere else.

Text-based, like test_workflows.py: no Azure calls. A heartbeat updates the message and a failed job is added to the poison
queue; Storage Queue Data Message Processor allows neither (403), so a run longer than the lease was thrown away and run again.
Storage Queue Data Contributor allows both, and is granted one queue at a time, never on the whole account.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

QUEUE_CONTRIBUTOR = "974c5e8b-45b9-4653-ba55-5f855dd0fb88"
QUEUE_READER = "19e7f393-937e-4f77-808e-94535e297925"
BLOB_CONTRIBUTOR = "ba92f5b4-2d11-453d-a403-e96b0029c9fe"


def _read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _storage() -> str:
    return _read("modules", "storage.bicep")


def _list(text: str, name: str) -> list[str]:
    match = re.search(rf"^var {name} = \[(.*?)\]", text, flags=re.M | re.S)
    assert match, f"no list {name}"
    return re.findall(r"[\w-]+", match.group(1))


def _role_ids(text: str) -> dict[str, str]:
    return dict(re.findall(r"^var (role\w+) = '([0-9a-f-]{36})'", text, flags=re.M))


def _worker_assignments() -> list[str]:
    # Every role assignment in the module whose principal is the workers' identity.
    blocks = re.findall(r"^resource \w+ 'Microsoft\.Authorization/roleAssignments@.*?^\]", _storage(), flags=re.M | re.S)
    return [block for block in blocks if "principalId: workerPrincipalId" in block]


def _per_queue_assignment() -> str:
    blocks = [block for block in _worker_assignments() if "scope: account" not in block]
    assert len(blocks) == 1, "the workers need one role assignment per queue"
    return blocks[0]


def test_the_worker_may_update_and_add_messages_on_each_queue():
    block = _per_queue_assignment()
    assert _role_ids(_storage())["roleQueueContributor"] == QUEUE_CONTRIBUTOR
    assert "'Microsoft.Authorization/roleDefinitions', roleQueueContributor)" in block
    # One assignment per entry of queueNames, each on that queue and named after it.
    assert re.search(r"for \(\w+, i\) in queueNames: \{", block)
    assert re.search(r"^\s*scope: queues\[i\]\r?$", block, flags=re.M)
    assert "name: guid(queues[i].id, workerPrincipalId, roleQueueContributor)" in block


def test_every_queue_a_worker_job_reads_and_its_poison_queue_is_covered():
    consumed = [
        queue
        for listed in re.findall(r"^\s*queueNames: \[(.*?)\]", _read("main.bicep"), flags=re.M)
        for queue in re.findall(r"'([\w-]+)'", listed)
    ]
    assert consumed, "main.bicep has no worker job queues"
    # Exactly these: a queue added to the list for something else would be handed to the workers as well.
    assert sorted(_list(_storage(), "queueNames")) == sorted(consumed + [f"{queue}-poison" for queue in consumed])


def test_the_worker_holds_no_queue_write_role_on_the_whole_account():
    ids = _role_ids(_storage())
    account_wide = [ids[name] for name in _list(_storage(), "workerRoles")]
    # The reader stays for the job scaler (queue length); nothing account-wide changes or takes a message.
    assert sorted(account_wide) == sorted([QUEUE_READER, BLOB_CONTRIBUTOR])
    account_blocks = [block for block in _worker_assignments() if "scope: account" in block]
    assert len(account_blocks) == 1
    assert "for role in workerRoles: {" in account_blocks[0]
    assert len(_worker_assignments()) == 2
    # Counted in the whole module too, so a single (non-loop) assignment cannot slip in beside them.
    assert _storage().count("principalId: workerPrincipalId") == 2
