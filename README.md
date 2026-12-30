# p1p-local

Check a Bambu Lab P1P, inspect AMS spools and start **one reviewed plate at a time** from a Linux terminal. The controller talks to the paired printer over your local network. It runs independently of ChatGPT.

## Will it work with my setup?

| Requirement | Supported setup |
| --- | --- |
| Computer | Linux, Python 3.10 or newer, standard library only |
| Printer | Bambu Lab P1P, 0.4 mm nozzle, microSD card, AMS |
| Pairing | A working local Bambu Studio pairing on the same trusted network. Starts require LAN Only and compatible firmware with Developer Mode enabled. |
| Material | PLA Basic reported by the AMS as GFA00, with matching color and remaining-weight estimates |
| Input | One sliced Bambu Studio plate per `.gcode.3mf` file |

This tool takes an already sliced plate. Use Bambu Studio to choose your printer, build plate, process and PLA profile. Other printers, materials, external spools, operating systems and slicer formats are outside the tested scope.

## First run

Open a terminal in the extracted or cloned project directory. You can keep it anywhere. The tests and diagnostic command work offline.

```sh
chmod +x p1p
python3 -m unittest -v
./p1p doctor
```

If the diagnostic reports a missing file or pairing, see [Finding Studio](#finding-studio). Once Studio is paired, run the following commands individually.

```sh
./p1p setup
./p1p status
./p1p list
```

Setup asks for your printer's serial number in a hidden terminal prompt, the exact name of your PLA filament preset, and the bed temperatures in °C for the first and later layers. Use the values from the preset for your installed build plate. Equal temperatures are supported. Enter the serial locally. Never paste your access code into a terminal command or a chat.

Compare the live job, temperatures and spools with the printer display. Stop if they disagree. A fresh list is empty until you add your own plate. Nothing in this section uploads files or starts a print.

## Register and check a plate

1. Slice a small, familiar model for the P1P in Bambu Studio. Inspect the preview, toolpath, plate, temperatures, supports and material. Export a single sliced plate.
2. Replace the example file path with yours. Choose a short name such as `clip`. Use letters, numbers, hyphens and underscores.
3. Run the following commands from the project directory.

```sh
./p1p add clip "/path/to/your/clip.gcode.3mf" --reviewed
./p1p list
./p1p check clip
```

`add` registers the file locally. It keeps the absolute path and a checksum. Keep that file in place and register a different name for a changed slice. `list` checks the saved files. `check` reads live printer readiness and prints the selected AMS slots. None of these commands starts the job. Use only trusted files that you reviewed. The checks cannot establish that arbitrary G-code is safe.

For identical colors, the controller selects the least-full eligible spool. It counts a backup only if Auto Refill is enabled and the printer reports a matching group with positive weight estimates. Otherwise one spool must cover the job. Both checks include a 10 g reserve. Confirm the physical material and quantity before starting.

## Start exactly one print

Only after confirming the intended job, removing the previous print and debris, and checking the correct build plate is seated and clear, run this command for that plate.

```sh
./p1p start clip --bed-clear
```

This can immediately cause heat and motion. The controller checks readiness, verifies the file on the SD card, checks the AMS again and sends one start request. There is no automatic advance to another job. If the result is uncertain, check the display and run `./p1p status` before considering a retry. The printer can continue even when this computer loses contact.

## Finding Studio

The defaults use the Bambu Studio Flatpak configuration and look for the printer certificate in a user or system Flatpak installation. If your layout differs, set these variables in the shell before running the commands.

| Variable | Value |
| --- | --- |
| `P1P_STUDIO_CONFIG` | Absolute path to the paired installation's `BambuStudio.conf` with an `access_code` mapping |
| `P1P_CA` | Absolute path to the trusted `printer.cer` supplied with that installation |

Use the certificate from your own installation. Do not disable TLS checks or share your Studio configuration. The controller checks the printer certificate against the selected serial number.

## Local files

Settings and reviewed jobs live in `$XDG_CONFIG_HOME/p1p-local/plates.json` (default `~/.config/p1p-local/plates.json`). The file holds a hash of the selected serial, the preset, temperature settings and job records. The access code remains in Studio. Runtime state uses `$XDG_STATE_HOME/p1p-local` (default `~/.local/state/p1p-local`). Keep both directories private.

To change printers or profiles, stop any running monitor, back up the settings file outside the project, move it out of the way and rerun setup. Review plates again for the new configuration. Setup will not overwrite an existing manifest.

## Optional desktop notifications

`./p1p watch` checks for pauses, problems, completion and lost contact. It requires `notify-send` and an active desktop session. To run it as a systemd user service, run the following from the project directory. Skip any link that already points to this checkout. If another application owns a destination, stop and resolve the conflict first.

```sh
mkdir -p "$HOME/.local/bin" "$HOME/.config/systemd/user"
ln -s "$PWD/p1p" "$HOME/.local/bin/p1p"
ln -s "$PWD/p1p-monitor.service" "$HOME/.config/systemd/user/p1p-monitor.service"
systemctl --user daemon-reload
systemctl --user enable --now p1p-monitor.service
systemctl --user status p1p-monitor.service
```

For nondefault paths, set the same environment variables in the service with `systemctl --user edit p1p-monitor.service` under `[Service]` using `Environment=NAME=/absolute/path`. Restart the service after changes. Disable it with `systemctl --user disable --now p1p-monitor.service`.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| Pairing missing | Verify local access in Studio under the same Linux account. Run `./p1p doctor`. |
| No broadcast | Run `./p1p discover`. Check the same LAN, Wi-Fi isolation and multicast settings. |
| Unsupported plate | Check that you exported one sliced plate with the configured PLA preset, P1P 0.4 mm nozzle and expected bed temperatures. |
| No matching filament | Check the AMS color, PLA Basic type, weight estimate and refill group. |
| No desktop alerts | Check `notify-send` in your desktop session and inspect the user service status. |

## Using a local assistant

A useful first request for an assistant with access to the project and the printer's network is the following.

> Read the README. Run the offline tests and doctor. If already configured, check status and list reviewed plates. Tell me what is ready and what still needs setup. Leave the printer idle and keep pairing information private.

Before any start, identify the exact job and obtain fresh confirmation that the installed bed is clear. A prior conversation or camera image cannot establish current readiness.
