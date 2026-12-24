class LiveBrokerAdapter:
    """Placeholder. Live execution methods remain intentionally locked until compliance approval."""

    def place_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def modify_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def cancel_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")
