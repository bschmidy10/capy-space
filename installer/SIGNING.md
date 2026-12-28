# Code-signing the Windows installer

Unsigned, `CapySpace-Setup.exe` makes Windows SmartScreen say **"Unknown publisher"**. The
[Windows installer workflow](../.github/workflows/windows-installer.yml) signs it with
[Azure Artifact Signing](https://learn.microsoft.com/azure/artifact-signing/overview) (formerly Trusted Signing) on
every `v*` tag, as soon as the repository variables below exist. Until then the step is skipped with a warning and the
installer ships unsigned, as before. Pull requests never sign.

**Cost:** the Basic tier, about $10 a month (5,000 signatures; a release uses one). Billing starts when the signing
account is created and isn't prorated.

**Who can sign:** an individual developer in the US or Canada, or an organization (company) in the US, Canada, EU, UK
and a few other countries. As an individual, the name on your ID becomes the publisher name Windows shows.

## One-time setup (about 30 minutes, plus identity checks)

1. **Azure subscription.** Sign in at [portal.azure.com](https://portal.azure.com) and create a pay-as-you-go
   subscription if you don't have one. For individual validation, the billing account type must be *Individual*, and
   its legal name and address must match your government ID (Cost Management + Billing > Properties).
2. **Register the provider.** Subscriptions > *your subscription* > Resource providers > `Microsoft.CodeSigning` >
   Register.
3. **Create the signing account.** Create a resource > *Artifact Signing Account*. Pick a resource group (for example
   `capy-signing`), a name (for example `capyspace`, letters and digits), a region (East US is fine) and the
   **Basic** tier. Note the region's endpoint, for example `https://eus.codesigning.azure.net/`.
4. **Give yourself the verifier role.** On the signing account: Access control (IAM) > Add role assignment >
   *Artifact Signing Identity Verifier* > your own account.
5. **Verify your identity.** Signing account > Identity validations > New identity > **Public** > Individual (or
   Organization). Individuals finish an ID and selfie check through Microsoft's partner. Organizations take 1 to 30
   business days. Wait for *Completed*.
6. **Create the certificate profile.** Signing account > Certificate profiles > Create > **Public Trust**. Name it
   (for example `capyspace-public`) and pick the identity from step 5.
7. **Let GitHub sign without a password (OIDC).**
   - Microsoft Entra ID > App registrations > New registration, named `capy-space-github-signing`. Note its
     *Application (client) ID* and *Directory (tenant) ID*.
   - In that app: Certificates & secrets > Federated credentials > Add > *GitHub Actions deploying Azure resources*.
     Organization `bschmidy10`, repository `capy-space`, entity type **Environment**, environment
     **`windows-signing`**. (The subject is `repo:bschmidy10/capy-space:environment:windows-signing`.)
   - On the signing account (or just the certificate profile): Access control (IAM) > Add role assignment >
     *Artifact Signing Certificate Profile Signer* > the `capy-space-github-signing` app.
8. **Add the repository variables.** GitHub > capy-space > Settings > Secrets and variables > Actions >
   **Variables** (none of these are secret; OIDC means there's no password to store):

   | Variable | Example |
   | --- | --- |
   | `AZURE_SIGNING_CLIENT_ID` | the app's Application (client) ID |
   | `AZURE_SIGNING_TENANT_ID` | the Directory (tenant) ID |
   | `AZURE_SIGNING_SUBSCRIPTION_ID` | the subscription ID from step 1 |
   | `AZURE_SIGNING_ENDPOINT` | `https://eus.codesigning.azure.net/` |
   | `AZURE_SIGNING_ACCOUNT` | `capyspace` |
   | `AZURE_SIGNING_PROFILE` | `capyspace-public` |
   | `AZURE_SIGNING_PUBLISHER` | the verified name from step 5, exactly as the certificate shows it (its CN) |

   `AZURE_SIGNING_ACCOUNT` is the switch: once it's set, tag builds and runs started by hand sign, and a run stops
   with the missing names if any other variable is empty. The `windows-signing` environment is created on the first
   signed run. Optionally, under Settings > Environments > `windows-signing`, limit it to `v*` tags and `main`.

## Checking it

Before the next release, try it without releasing anything: GitHub > Actions > *Windows installer* > Run workflow, on
`main`. The run signs a 0.0.0 installer, checks the publisher name, certificate chain and timestamp, and keeps the
result as a download on the run. Nothing is published.

The next `v*` tag's *Windows installer* run shows "Signed by: CN=…" in its *Check the signature* step, and fails
rather than shipping a broken signature. On a PC: right-click `CapySpace-Setup.exe` > Properties > Digital Signatures.

SmartScreen also weighs download reputation, so the first few signed releases can still show a "Windows protected
your PC" prompt, now naming you as publisher. It goes away as the signed downloads build reputation; keep the same
identity and certificate profile so that reputation carries over between releases.

## Not covered yet

- The uninstaller (`unins000.exe`), the native components that `install.ps1` downloads, Capy's scripts, llama.cpp and
  the Python packages aren't signed by Capy. SmartScreen doesn't check them, because none is opened from a browser
  download, and `install.ps1` verifies the native components against `native/release-manifest.json`.
- **Smart App Control** (Windows Security > App & browser control) is stricter: where it is on, Windows can block any
  of those files, even with a signed installer. Capy isn't expected to work there yet.
