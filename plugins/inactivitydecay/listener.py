from typing import TYPE_CHECKING

from core import EventListener, Server, event

if TYPE_CHECKING:
    from .commands import InactivityDecay


class InactivityDecayListener(EventListener["InactivityDecay"]):
    @event(name='onPlayerStart')
    async def onPlayerStart(self, server: Server, data: dict) -> None:
        if data.get('id') != 1 and data.get('ucid'):
            # Record immediately in memory, before DB/other listeners finish.
            self.plugin.connected(data['ucid'])
