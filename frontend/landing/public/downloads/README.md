# Download staging

Release binaries are generated locally and intentionally excluded from Git. Run
`npm run stage:downloads` after the Android and Linux desktop builds; the command
copies the three artifacts here and writes `SHA256SUMS` plus a release manifest.
