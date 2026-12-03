# Testing on Home Assistant Green

Use the separate Music Assistant DEV SERVER app with its own data. The provider repository must first be public on GitHub.

Set **Provider repository** to the repository and branch, for example:

`ChristianBeeston/music-assistant-lg-musicflow@main`

The dev app fetches the repository on every restart. Keep production Music Assistant 2.10.15 stopped only if the dev app reports a port conflict; otherwise leave production untouched until instructed by the add-on.
