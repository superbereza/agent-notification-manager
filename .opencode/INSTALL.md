# Installing for OpenCode

No marketplace — add to your `opencode.json` (global `~/.config/opencode/opencode.json` or project):

```json
{ "plugin": ["agent-notification-manager@git+https://github.com/superbereza/agent-notification-manager.git"] }
```

Restart OpenCode. The plugin (`.opencode/plugins/agent-notification-manager.js`) registers this repo's
`skills/` directory — no symlinks. Adapted from [obra/superpowers](https://github.com/obra/superpowers) (MIT); verify against your OpenCode version.
