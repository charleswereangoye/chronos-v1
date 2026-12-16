# Security policy

## Supported versions

The latest release and the `main` branch get security fixes.

## Reporting a vulnerability

Please **don't open a public issue** for a security problem.

Report it privately on GitHub instead: on the repository, open the **Security** tab and choose
**Report a vulnerability** ([direct link](https://github.com/charleswereangoye/chronos-v1/security/advisories/new)).
Only the maintainer sees the report.

Please include what's affected, steps to reproduce, and the impact you expect. You'll get a reply
within a few days; a fix is prepared privately and published with credit to you, unless you'd rather
stay anonymous.

## What's in scope

Chronos runs on its owner's machine with their keys, so the most important issues are:

- anything that lets someone other than the owner use the bot or read its data;
- an outward action (post, message, email) happening without the owner's approval;
- text from the web, email or a calendar steering an AI into an action, or getting past the
  prompt-injection screen;
- secrets or personal data written to logs, git, or anywhere outside `data/`;
- a downloaded model or package accepted without its checksum matching.
