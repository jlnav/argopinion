"""Harness status card — used by the Harnesses page (Sync Center + Switcher).

Props (NiceGUI pattern: factory function, e.g. harness_card(status, on_toggle, on_preview, on_sync)):
- header: harness name + installed dot (✓ green / ✗ grey) + config path (truncated, copy button)
- body:   enabled checkbox (include in Sync All), current backend → model chip,
          last sync time, backup availability (Undo hint)
- actions: [Preview diff] [Test] [Sync]  (destructive-looking actions always confirm)
- footer states: syncing… spinner / ✓ synced <ts> / ✗ error message

TODO: implement with ui.card + ui.checkbox + ui.button; wire callbacks to
services.propagate and harnesses registry.
"""
