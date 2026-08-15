# Public downloads are build output

Do not place binaries in this directory. `npm run build` removes this directory
from the output and republishes only a validated signed release staged in
`../../release-downloads/`. This prevents an old local artifact from becoming a
current public download merely because it was left under Astro's public root.
