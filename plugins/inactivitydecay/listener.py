from core import EventListener, Server, event


class InactivityDecayListener(EventListener):
    @event(name='onPlayerStart')
    async def onPlayerStart(self, server: Server, data: dict):
        if data.get('id') != 1 and data.get('ucid'):
            # Record immediately in memory, before DB/other listeners finish.
            self.plugin.connected(data['ucid'])
