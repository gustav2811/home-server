# Family media SSO design

Status: design, 8 December 2026. Nothing in this design has been applied.

**Decided 8 Dec: option B, Cloudflare Access as the OIDC provider.**
Supabase (option A) is kept below for reference only.
Part of the [rollout plan](family-media-access-plan.md) and the
[security model](family-media-security-model.md).

## Goal

Family members sign in to `tv.klingbiel.org` with **Sign in with Google**,
checked against an owner-managed list of emails. No Jellyfin passwords exist
for family, and nobody can guess one over the internet. TVs (Wholphin) keep
using Quick Connect, approved from a phone session that was created by SSO.

## Where the security gain comes from

SSO by itself doesn't make the public Jellyfin safer. Its gain comes from
**removing the password login from the internet**:

| | Passphrases (current plan) | SSO + password login blocked at the edge |
| --- | --- | --- |
| How family prove who they are | A passphrase the owner hands out | Their Google account, with Google's own 2FA, passkeys and breach detection |
| Internet-facing password check | `POST /Users/AuthenticateByName` is open to the internet (fail2ban + geo filter) | **Blocked at the edge Caddy for internet clients.** Only SSO and Quick Connect remain. No password guessing is possible. |
| Credentials stored on the home server | Family password hashes in Jellyfin's database | Random, unused passwords. The home server holds no secret that works anywhere else. |
| Offboarding | Disable the Jellyfin user | Remove the email from the allowlist **and** disable the Jellyfin user, which also revokes device tokens such as the TV |
| New risk | — | An SSO plugin in Jellyfin's authentication path. The Jellyfin 12 builds are forks, some still in beta. A bug in it could be an auth bypass. Pin the version and review its updates. |
| New dependency | — | Logins need the identity provider to be up. Already-signed-in devices and TVs keep working when it's down. |
| Unchanged | The main residual risk: a bug in Jellyfin itself on the public endpoint | Same |

Net: a real improvement, as long as the edge also blocks password login for
internet clients. The admin account keeps a local password and stays
LAN/tailnet-only, as already designed.

## Architecture

```
Phone (Jellyfin app / browser)
  → tv.klingbiel.org login page → "Sign in with Google" (SSO plugin button)
  → Identity provider (IdP): Google login + email allowlist
  → back to tv.klingbiel.org/sso/OID/redirect/<provider>
  → plugin creates or links the Jellyfin user (non-admin, family policy)
  → Jellyfin session on the phone

TV (Wholphin)
  → "Quick Connect" shows a 6-digit code
  → phone (SSO session) → Settings → Quick Connect → enter the code → TV signed in

Requests
  → Jellyfin Enhanced plugin (server side) → Seerr (tailnet-only) as that Jellyfin user
```

**Edge rule (new):** the edge Caddy returns 403 for
`POST /Users/AuthenticateByName` (and the legacy `/Users/*/Authenticate`)
when the request comes from the internet. Requests from the LAN and tailnet
reach Jellyfin directly, not through the edge, so the admin is unaffected.
Quick Connect (`/QuickConnect/*`, `/Users/AuthenticateWithQuickConnect`) and
`/sso/*` stay open.

## Identity provider options

### A. Supabase Auth as the OAuth 2.1 / OIDC server (owner's preference)

| Aspect | Detail |
| --- | --- |
| Fit | Supabase Auth acts as an OIDC provider, with authorization code + PKCE, a userinfo endpoint and discovery. Google is the social login. The allowlist is "sign-ups disabled + invite each email", or a *before user created* auth hook that checks a table. |
| Maturity | **Public beta.** Free during the beta. ID tokens need the project switched to **asymmetric JWT signing**; it fails with HS256. |
| Extra build | Supabase doesn't host the login and consent screen. **You build a small web page** at the project's authorization path that signs the user in with Google and approves the request. A single Next.js page on Vercel next to `household.klingbiel.org` would work. You own that code. |
| Account constraints | The org is on the **Free plan with 2 active projects already** (`finance-data`, `coffee-tracking`). A new project would mean pausing one, or upgrading. Free projects **pause after about 7 days of low activity**, which breaks sign-in until someone resumes the project. A quiet week in January would cause exactly that. Realistically this needs the **Pro plan** (about US$25/month). |
| Must not | Reuse `finance-data` as the identity provider. Keep media identity separate from the finance data and its sign-in. |
| Security | Good if done carefully, but you'd own the consent page, the allowlist logic and the key settings. A mistake there is yours. |

### B. Cloudflare Access as the OIDC provider (recommended)

| Aspect | Detail |
| --- | --- |
| Fit | Zero Trust → Access → **SaaS application → generic OIDC**. Google is the login method. An Access **policy lists the allowed emails**, which is exactly "preload emails, Google proves it". Jellyfin gets standard issuer, token, JWKS and userinfo URLs. |
| Maturity | Generally available. Cloudflare hosts the login and consent screens, so there's no code to write. |
| Account constraints | Free for up to 50 users. You're moving `klingbiel.org` to Cloudflare anyway, and that account gets a passkey in the domain-move checklist. |
| Security | The allowlist, Google login and session lifetime are managed policy, not your code. Access logs show every login. |

### C. Self-hosted (Pocket ID, Authentik) — not recommended here

A self-hosted provider would also have to be public, which adds a second
internet-facing service on the home server. That works against the "don't
compromise the home server" goal.

**Recommendation:** B. Supabase works, but it needs a hand-built consent page,
a paid plan to avoid pausing, and a beta feature. That's more work *and* more
places to get it wrong. Cloudflare Access gives the same user experience with
less of your own code on the authentication path. If you want Supabase for
other reasons, such as a family portal you'll build on later, A is viable with
a dedicated project on the Pro plan.

## Jellyfin side

- **Plugin:** the original `9p4/jellyfin-plugin-sso` is archived and doesn't
  load on Jellyfin 12 (.NET 10). Candidates: **K0lin fork v5.1.0** (targets
  Jellyfin 12, and fixed the linking flow after Jellyfin 12 disabled the legacy
  auth header), or the **Flowfin `5.0.0-JF12-beta`** builds. Pick one, pin it,
  and read its code before trusting it in the authentication path.
- **Provider config:** OIDC endpoint = the IdP discovery URL. Scopes `openid
  email profile`. Username claim `email`, or a stable `sub`-based name. **No
  admin role mapping**: SSO can never grant admin. Enable user auto-creation,
  with library access limited to Movies and Shows.
- **Login button:** add a "Sign in with Google" link to Jellyfin's login
  disclaimer (Branding), pointing at `/sso/OID/start/<provider>`.
- **Clients:** works in Jellyfin web and the official Jellyfin Android and iOS
  apps, which wrap the web UI. Native clients such as Swiftfin, Findroid and
  **Wholphin** sign in with **Quick Connect** from an SSO session.
- **Seerr:** the Jellyfin Enhanced plugin calls Seerr for the signed-in Jellyfin
  user. SSO-created users must exist in Seerr: run Seerr's *Import Jellyfin
  users* after onboarding, or schedule it. Seerr never sees a password.
- **Existing users:** you and Cara keep local accounts. Users created before SSO
  can be linked by matching usernames, so TVs already set up with Quick Connect
  keep their tokens.

## Onboarding with SSO

1. Owner adds the email to the allowlist: an Access policy (B) or the invite or
   allowlist table (A).
2. Person opens the Jellyfin app → `tv.klingbiel.org` → **Sign in with
   Google**. Their Jellyfin user is created automatically.
3. Owner runs the Seerr import, which makes requests work.
4. TV: Wholphin → Quick Connect → approve the code on the phone.

## Timing

SSO needs a Jellyfin 12 plugin fork, an IdP setup and the edge rule, all tested
from outside. Two options:

- **SSO from day one:** build and test it in week 2 (15–21 Dec). Keep
  passphrases ready as a fallback if the plugin misbehaves.
- **Passphrases at Christmas, SSO in January:** less risk during the visit. The
  later switch links existing users, so TVs don't need setting up again.

## Verification (adds to the security model checklist)

- [ ] From outside: `POST /Users/AuthenticateByName` returns 403 for a family
      user **and** for the admin. Quick Connect and `/sso/` work.
- [ ] A Google account not on the allowlist is refused at the IdP, and no
      Jellyfin user is created.
- [ ] An SSO-created user is non-admin, sees only Movies and Shows, and can't
      reach the dashboard.
- [ ] Remove a person from the allowlist and disable their Jellyfin user.
      Their phone and TV lose access.
- [ ] IdP down (simulate by disabling the app): existing sessions keep
      playing, and new SSO logins fail cleanly.

## Sources

- [Supabase OAuth 2.1 server](https://supabase.com/docs/guides/auth/oauth-server) and [getting started](https://supabase.com/docs/guides/auth/oauth-server/getting-started)
- [Supabase project pausing](https://supabase.com/docs/guides/platform/free-project-pausing)
- [Cloudflare Access generic OIDC SaaS app](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/saas-apps/generic-oidc-saas)
- [9p4 jellyfin-plugin-sso](https://github.com/9p4/jellyfin-plugin-sso), [K0lin fork v5.1.0](https://newreleases.io/project/github/K0lin/jellyfin-plugin-sso/release/v5.1.0), [Flowfin JF12 beta](https://newreleases.io/project/github/Flowfin/jellyfin-plugin-sso/release/5.0.0-JF12-beta.87)
- [Jellyfin 12.0 security changes](https://www.helpnetsecurity.com/2026/09/08/jellyfin-12-0-security-fixes/)
