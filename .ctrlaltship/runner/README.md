# UiPath sign-in for a runner

The runner adds a UiPath access token to each request to UiPath.
It gets the token from a helper that it runs, and the helper renews the token before it ends.

| File | Use |
| --- | --- |
| `uipath-token` | Prints the access token. `--login` signs in with a browser. |
| `setup-uipath` | Installs the helper on a runner and adds the `uipath` connection. |

## Set up a runner

Run this in the repository, on the runner:

```sh
.ctrlaltship/runner/setup-uipath --product-id <product id> --domain alpha|staging|cloud
```

- `--home` is the runner's data folder. The default is `$CTRLALTSHIP_HOME`, or `~/.ctrlaltship`.
- `--ref` is the Git ref that has the helper. The default is `origin/main`.
- `--no-login` does not sign in.
- Setup signs in when the helper cannot print a token. Finish the sign-in in the browser.
- Restart the runner when setup says the connection changed.

## Keep the helper current

The source of the helper is on `main`. The runner runs only its copy.
Run setup again after the helper changes. It updates the copy and keeps the login.

## Where the login is kept

`<home>/logins/uipath/` holds the helper, `settings.json` (the domain) and the login (`.env`, `.uipath/`).
Only you can read this folder. Never commit it.
