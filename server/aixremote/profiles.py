"""Device profiles: what each kind of device's controls mean to aix.

A device announces its kind in `hello`. The profile maps its control ids to roles the controller understands
(`talk`, `approve`, `deny`, `dial`) and its light ids back from roles. Adding a device is adding an entry here.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    name: str
    buttons: dict[str, str]  # device button id -> role (the dial's press is a button too)
    dial: str  # id of the dial; its ticks arrive as `dial` messages
    lights: dict[str, str]  # role -> device light id
    labels: dict[str, str] = field(default_factory=dict)  # role -> what the overlay calls that control

    def role_of(self, control: str) -> str | None:
        return self.buttons.get(control)


PROFILES: dict[str, Profile] = {
    # Ulanzi Vibe Key AU05: three keys, a wheel that turns and clicks, lights under keys 2 and 3 and the wheel
    # (key 1 cannot be lit in the mode the driver uses).
    "ulanzi-au05": Profile(
        name="Ulanzi Vibe Key AU05",
        buttons={"key1": "talk", "key2": "approve", "key3": "deny", "knob": "dial"},
        dial="knob",
        lights={"approve": "key2", "deny": "key3", "dial": "knob"},
        labels={"talk": "key1", "approve": "key2", "deny": "key3", "dial": "wheel"},
    ),
}
