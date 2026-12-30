# Roblox Rare Username Finder (Pipelined 2-Stage)

A fast desktop GUI for finding available Roblox usernames using a **pipelined 2-stage architecture**:
1. **Stage 1 (Batch Pre-Filter):** Concurrent workers send up to `100` usernames per request to `POST https://users.roblox.com/v1/usernames/users` (`excludeBannedUsers: false`) to immediately discard taken/banned names.
2. **Stage 2 (Final Validation):** Separate concurrent workers validate only the surviving candidates against `GET https://auth.roblox.com/v1/usernames/validate` to ensure they pass Roblox's content filter and username history rules.
3. **Live Scan Log:** Every checked username is displayed in real time with its exact status (`TAKEN (Batch)`, `UNAVAILABLE (...)`, or `AVAILABLE`), and available names are added to the right-hand list and saved to `available_usernames.txt`.

## Run

```bash
cd /home/yoka/roblox-username-finder
python3 app.py
```

## Modes

- **Pattern Brute-Force:** `C` = consonant, `V` = vowel, `L` = letter (`a-z`), `D` = digit (`0-9`), `_` = underscore.
- **Raw Brute-Force (3–6 chars):** Configurable length and character sets.
- **Words + Numbers:** Combines generated 4-letter `CVCV` words or a custom wordlist file with `0–3` digit suffixes (and optional `_`).
