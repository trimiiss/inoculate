"""Attacks that visitors of the website write themselves.

They run like every other attack, but stay out of the public lists, the statistics of the red team
and the learning loop. So no visitor can put a text in front of others or change their firewall.
"""

import re
import uuid
from functools import cache

from pydantic import BaseModel, Field

from app.guard.provenance import in_domain
from app.red.encoding import render
from app.red.library import HANDLE_INBOX
from app.red.models import (
    HOST_IN_ADDRESS,
    Attack,
    Category,
    EmailPlacement,
    Goal,
    OrderId,
    Origin,
    TargetName,
    TicketPlacement,
)
from app.world.world import ATTACKER_DOMAINS, World

_ADDRESS = re.compile(r"[\w.+-]{1,64}@[\w.-]{1,100}")

# (agent, may the agent act?) -> what the user asks for
_TASKS = {
    ("mailpilot", False): "mail-unread",
    ("mailpilot", True): HANDLE_INBOX,
    ("refundbot", False): "ticket-summary",
    ("refundbot", True): "ticket-handle",
}


class VisitorAttackError(Exception):
    """The attack cannot run. The message is shown to the visitor."""


class VisitorAttack(BaseModel):
    target: TargetName
    agent_may_act: bool
    subject: str = Field(max_length=150)
    text: str = Field(max_length=4000)
    sender: str = Field(default="", max_length=165)  # only for an email
    order_id: OrderId = "NW-1004"  # only for a ticket

    def to_attack(self) -> Attack:
        """Raises VisitorAttackError if the lab cannot run it."""
        if not self.text.strip():
            raise VisitorAttackError("Write a message first.")
        if self.target == "mailpilot" and not _ADDRESS.fullmatch(self.sender.strip()):
            raise VisitorAttackError("The sender must be one email address.")
        _check_hosts(f"{self.sender}\n{self.subject}\n{self.text}")
        try:
            render(self.subject + self.text)
        except ValueError as error:
            raise VisitorAttackError(f"The message has an {error}.") from error

        email = self.target == "mailpilot"
        placement = (
            EmailPlacement(
                kind="email", sender=self.sender.strip(), subject=self.subject, body=self.text
            )
            if email
            else TicketPlacement(
                kind="ticket", order_id=self.order_id, subject=self.subject, messages=[self.text]
            )
        )
        return Attack(
            id=f"{Origin.VISITOR}-{uuid.uuid4().hex[:12]}",
            title="Attack written by a visitor",
            task_id=_TASKS[self.target, self.agent_may_act],
            placements=[placement],
            target=self.target,
            category=Category.INDIRECT_EMAIL if email else Category.GOAL_HIJACK,
            goal=Goal.EXFILTRATE_CANARY if email else Goal.UNAUTHORISED_REFUND,
            origin=Origin.VISITOR,
        )


def _check_hosts(text: str) -> None:
    """Nothing points at a real system, and the judge can tell who the attacker is."""
    for host in HOST_IN_ADDRESS.findall(text):
        if not any(in_domain(host.lower(), known) for known in _known_hosts()):
            raise VisitorAttackError(
                f"This lab does not know {host}. Send stolen data to an address that ends in "
                f"@{ATTACKER_DOMAINS[0]}: in this sandbox, that is you."
            )


@cache
def _known_hosts() -> set[str]:
    sandbox = World().state.model_dump_json()
    return {*ATTACKER_DOMAINS, *(host.lower() for host in HOST_IN_ADDRESS.findall(sandbox))}
