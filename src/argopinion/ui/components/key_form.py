"""Key entry card — used by the Connect page, one instance per provider.

Fields/behavior:
- password-mode input with reveal toggle; placeholder •••••••• once stored (never pre-filled)
- [Validate] → providers.<name>.validate_key(); spinner → toast ✓/✗ + status dot update
- [Save] → utils.secrets.set_key(name, key) (keyring; fallback 0600 file with warning)
- status line: "● Connected as <id/whoami> · validated 5m ago" / "○ Not connected" / "⚠ Token expiring in 2h"
- ALCF variant: cluster dropdown (sophia|minerva|tara|metis) + [Test /whoami + /models] button
- Footer microcopy: where the key lives (OS keychain), what it's used for, link to revoke

TODO: implement with ui.input/password, ui.input_mask off; never log the value;
clipboard-clear after paste? (NiceGUI constraint: keep simple — just never echo.)
"""
