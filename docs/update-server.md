# Update the server with one click

The button installs the newest version that is merged to `main`. Your data stays on the Docker volume.

## Set up the button (once, on your Windows PC)

1. Run `git pull` in this folder.
2. Double-click `setup-update-button.cmd`.
3. Type the server login (`name@address`), then your server password.

The setup makes an SSH key without a password. On the server, this key can only start an update. The login stays on your PC and is not in this public repository.

## Use it

Double-click **Update TRMNL** on the desktop. `server/update.sh` then runs on the server:

1. It downloads the `server` folder of `main` from GitHub.
2. It builds the new version. If the build fails, the running version stays as it is.
3. It restarts the container and checks that the page answers and uses the same data volume. If not, it puts the previous version back.

It replaces the files in the server folder, so changes made by hand on the server are lost.

## Add a phone

The app needs its own SSH key. On the server, run `bash ~/trmnl/update.sh --allow-key`, paste the public key of the app and press Enter. That key can also only start an update.

## Remove a button

Delete its line, which contains `update.sh`, from `~/.ssh/authorized_keys` on the server.
