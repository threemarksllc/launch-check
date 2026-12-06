# launch-check

**Is my iOS app ready to submit?** A free, read-only Claude Code skill that reads your App Store Connect record and your Xcode project, then lists what App Store Connect will refuse or quietly get wrong, before you submit.

```
✓ Build: 14 (valid)
✗ Availability: no territories set → would show 'Removed from sale' after approval (trap 02)
✗ Price: no price schedule → Apple refuses the submission (trap 11)
✗ Shared scheme: none in xcshareddata/xcschemes → Xcode Cloud can't see your scheme. In Xcode: Product → Scheme → Manage Schemes → tick Shared (trap 18)
! Release: after approval → it goes live the moment Apple approves …
? Check by hand · Agreements: App Store Connect → Business: no agreement waiting for the Account Holder (trap 12)

3 to fix before you submit.
```
(Example output, shortened.)

It checks:
- **App Store Connect:** availability (countries), price schedule, content rights, App Review contact, build attached to the version, privacy policy URL, age rating, category, screenshots, release type, encryption answer.
- **Your Xcode project:** signing team, a shared scheme for Xcode Cloud, a privacy link inside the app.

Every ✗ comes with a plain explanation and where to fix it by hand.

**It only reads.** Every request it sends to Apple is a GET; the tool has no code that can change your account. One Python file, standard library only, nothing to install. It signs Apple's login token with the `openssl` that ships with macOS. Your API key stays on your Mac.

## Install

You need a Mac with Xcode and Claude Code, a paid Apple Developer Program membership, and your app's record in App Store Connect.

From your app's project folder:

```bash
npx -y skills add threemarksllc/launch-check --skill launch-check --agent claude-code
```

Or by hand:

```bash
git clone --depth 1 https://github.com/threemarksllc/launch-check /tmp/launch-check
mkdir -p .claude/skills
cp -R /tmp/launch-check/skills/launch-check .claude/skills/
```

Everything lives in one folder: `.claude/skills/launch-check/` (the skill plus `scripts/rfd.py`).

Restart Claude Code so it picks up the skill.

## Set up (once)

1. In App Store Connect, open **Users and Access › Integrations › App Store Connect API**. Make a key with the **App Manager** role and download the `.p8` file (you can only download it once). If you only see **Request Access**, the Account Holder has to click it once.
2. Move the key where Apple's tools look, without renaming it:
   ```bash
   mkdir -p ~/.appstoreconnect/private_keys
   mv ~/Downloads/AuthKey_*.p8 ~/.appstoreconnect/private_keys/
   ```
3. Tell Claude: **"Set up the launch check."** It asks for your Key ID, Issuer ID and bundle ID, then makes one read-only test call. Settings are saved in `~/.appstoreconnect/rfd.json` in your home folder, so they never end up in git.

## Use

Ask Claude:

> Is my app ready to submit?

Run it again after each fix. You can also run it yourself: `python3 .claude/skills/launch-check/scripts/rfd.py check`.

## Where it came from

We wrote it while shipping our own app, [Preamp](https://preamp.audio), to the App Store with Claude Code. The code was the easy part; most of the lost time went to App Store Connect. The trap numbers refer to write-ups of the walls we hit, with the fix for each: [threemarksllc.com/ready-for-distribution](https://threemarksllc.com/ready-for-distribution#traps).

- **Free one-page launch checklist (PDF):** [get it here](https://buy.polar.sh/polar_cl_vkYDyvt8Z4CBOMpUzGFffyCu0GZ8gUX2DwCgD2BI5RN) (asks for an email).
- **The full kit, Ready for Distribution:** all 24 traps, plus five more Claude Code skills that make the fixes: set the countries and price, fill in content rights and the review contact, upload builds and screenshots, add TestFlight testers, submit and release. Every change shows you exactly what it will send and waits for your yes. [threemarksllc.com/ready-for-distribution](https://threemarksllc.com/ready-for-distribution)

## License

MIT. A [Three Marks](https://threemarksllc.com) product. Not affiliated with or endorsed by Apple. App Store, TestFlight and Xcode are trademarks of Apple Inc.
