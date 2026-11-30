# Updating Loudscribe

Work in the installed skill folder (the folder containing the active `SKILL.md`).
Read the installed version from `loudscribe/__init__.py`. This also works before the
user has installed Python or downloaded the models.

1. Look up the stable tags of the official repository, `https://github.com/kjsanjay/loudscribe-skill`.
   With Git, use `git ls-remote --tags --refs https://github.com/kjsanjay/loudscribe-skill.git`.
   Without Git, use the repository's GitHub tags page or tags API. Pick the highest
   `vMAJOR.MINOR.PATCH` by comparing the three numbers. If the lookup fails, report the
   installed version and that the latest version could not be verified.
2. For a version check, report both versions and finish. For an update, continue only
   if the published version is newer. Check for a running Loudscribe processing job
   (including detached jobs) before changing files or packages. If one is running,
   let it finish first. A leftover `technical/run.lock` file alone does not mean a job is running.
3. Update the installed skill using the method that matches its folder.
   - **Git checkout.** Check that the installed folder is the checkout root and its origin
     is the official repository. Check for local changes, including untracked files.
     Fetch the chosen tag from the official origin and, in a clean checkout, run
     `git merge --ff-only <tag>`. Verify that HEAD is the tag's commit. If the checkout
     has local work or has diverged, report the conflict and preserve the user's copy.
   - **Downloaded copy.** Download the source archive for the chosen tag from the official
     repository and unpack it in a temporary folder. Verify its skill name and package version.
     Compare the installed files with the official archive for the *installed* tag, allowing
     for platform line endings and generated Python caches. If local edits or extra user files
     are present, keep them and ask how to proceed. If the installed folder matches, stage
     the new folder on the same filesystem, move the old one to a backup outside the agent's
     skills directory, then move the staged folder into its place. Restore the backup if the
     replacement fails. Keep it through verification.
4. Read the version from the updated folder. If the Loudscribe virtual environment exists,
   run its Python from the updated skill folder with `-m loudscribe --version` and
   `-m loudscribe doctor`. Use `doctor --no-music-removal` for an existing quiet-only
   installation. Compare the old and new requirements. If applicable pins changed or
   the check reports missing packages or models, follow the updated skill's install
   instructions for this computer and rerun the check. Preserve the existing processing
   mode. If the environment has never been installed, the package version check suffices.
5. Report the old and new versions and the check result, including any setup still needed.
   After successful verification, remove the temporary backup made by this update. Existing
   recordings and results are outside the scope of the update.
