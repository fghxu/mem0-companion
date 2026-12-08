# Workspace instructions

## mem0-local memory tools (user scope convention)

- For personal facts ("my …", preferences, workflow notes): call `add_memory` /
  `search_memory` **without** `user_id`. The server defaults it to this machine's
  user (lower-cased Windows username, override: `MEM0_USER_ID`).
- **Never invent or guess a user_id** from conversation content — names mentioned
  in chat (human or test names like "Alex") are data, not identity.
- Only pass an explicit `user_id` when the user names a genuinely different scope.
- After saving a memory, confirm briefly what was stored and under which scope.
