"""Explicit offline send/online callbacks for experimental/workspace/fleet.tick.

One private grant per dedicated queue. No socket, browser, Provider or automatic launch.
"""
import os

import policy
from native_mcp074.workspace import decode, digest, identifier, persist, private_dir, receipt, require


class Handoff:
    def __init__(self, state, task, slot):
        private_dir(state)
        self.state, self.task = state, identifier(task)
        require(type(slot) is int and slot in (1, 3, 4, 9))
        self.slot = slot
        self.recipient = 'dot' + str(slot)
        raw = policy.read_member(state, task + '.json')[0]
        grant = decode(raw)
        require(grant['fleet'] is True and grant['task'] == task and grant['recipient'] == self.recipient)
        self.binding, self.prompt = digest(raw), grant['prompt']
        self.dispatch = task + '.dispatch'
        self.held = task + '.held'

    def online(self, slot):
        from experimental.workspace import fleet
        return (type(slot) is int and slot == self.slot
                and not os.path.lexists(fleet.ROOT / 'pause')
                and not os.path.lexists(fleet.ROOT / ('pause' + str(slot)))
                and not os.path.lexists(self.state / self.dispatch))

    def send(self, slot, task, prompt):
        if type(slot) is not int or slot != self.slot or task != self.task:
            return None
        try:
            private_dir(self.state)
            if prompt is not None:
                # fleet committed its claim. Publish a single local invitation; stay unknown.
                require(prompt == self.prompt and not os.path.lexists(self.state / self.dispatch))
                require(not os.path.lexists(self.state / self.held))
                require(digest(policy.read_member(self.state, task + '.json')[0]) == self.binding)
                persist(self.state, self.dispatch if self.online(slot) else self.held, self.binding.encode())
                return None
            # Only a durably withheld invitation can be released. A missing
            # dispatch alone is never permission to send or to retry.
            if not os.path.lexists(self.state / self.dispatch):
                require(self.online(slot) and not os.path.lexists(self.state / (task + '.claim')))
                require(policy.read_member(self.state, self.held)[0] == self.binding.encode())
                require(digest(policy.read_member(self.state, task + '.json')[0]) == self.binding)
                persist(self.state, task + '.released', self.binding.encode())
                persist(self.state, self.dispatch, self.binding.encode())
                return None
            require(policy.read_member(self.state, self.dispatch)[0] == self.binding.encode())
            record = receipt(self.state, task, self.recipient)
            require(record['grant'] == self.binding and record['prompt_sha256'] == digest(self.prompt.encode()))
            return record['answer']
        except (KeyError, OSError, TypeError, ValueError, RecursionError):
            return None
