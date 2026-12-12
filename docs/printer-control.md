# Controlling the printer: what is possible

Research of 2026-12-12 on a Kobra X (model id 20030) with its 4-slot rack and no ACE. **Nothing here is built
into this server**, which still sends nothing to a printer. Each fact says who proved it.

- **us**: tried on our printer. Only harmless things were: reading state, and the camera light on and off.
- **others**: stated as tested by one of the projects at the end, on a Kobra X with firmware 2.0.2.8.
- **stated**: written in their documentation or code, not marked as tested.

## The choice that decides everything: LAN mode or cloud

The printer is in one mode at a time (stated; our printer, in cloud mode, did not answer LAN discovery: us).

| | Cloud mode | LAN mode |
|---|---|---|
| Phone app, printing from the slicer over the internet, cloud integrations | Work | **Stop working** |
| Works without internet or account | No | Yes |
| Print, pause, resume, stop, speed | Yes | Yes |
| Rack: read colours, change a slot's material and colour, feed and retract | Yes | Yes |
| Move axes | No service found | Yes |
| Camera as a picture a program can read | **No**: Agora/WebRTC inside the app only | **Yes**: an ordinary video stream |

LAN mode is switched on at the printer's screen.

## Cloud route, through Home Assistant

The `anycubic_ha_integration` custom component (GPL-3.0: use it, do not copy its code) offers these services. An
agent with access to Home Assistant needs nothing else.

| Job | Service or entity | Proof |
|---|---|---|
| State, temperatures, progress, rack slots | sensors | us |
| Camera light | light entity | us |
| Upload G-code and print | `print_and_upload_no_cloud_save`, `print_and_upload_save_in_cloud`, with `slot_number` giving the rack slot of each print colour in order, e.g. `[1, 2]` | stated |
| Print a stored file | `print_file_local`, `print_file_udisk` | stated |
| List stored files | `request_file_list_local` | us: accepted, gave no list |
| Pause, resume, cancel | buttons | stated |
| Speed | `change_print_speed_mode`: 1 quiet, 2 standard, 3 sport | stated |
| Temperatures and fans while printing | `change_print_target_nozzle_temperature`, `..._hotbed_temperature`, `change_print_fan_speed` and the aux and box fans | stated |
| Slot material and colour | `multi_color_box_set_slot_pla`, `_petg`, `_abs`, `_asa`, `_pa`, `_pc` and others: `box_id` (-1 is the printer's own rack), slot 1 to 4, RGB | stated |
| Feed and retract filament | `multi_color_box_filament_extrude`, `..._retract` | stated |

Setting a slot writes the plain material name: a slot that reads "PLA Matte" would probably become "PLA".

## LAN route, straight to the printer

Best written description: `docs/PROTOCOL.md` of Nino6689/anycubic-lan (MIT).

1. A signed HTTP exchange on port 18910 gives the address and credentials of a message broker in the printer.
2. Commands go as JSON over MQTT with TLS on port 9883; the printer reports on topics of its own.
3. The camera is started by a command and then read as HTTP-FLV on port 18088 (`ffmpeg` can take one frame).
   Opening it switches the light on.

| Job | Proof |
|---|---|
| Upload, start, pause, resume, stop, speed mode, mapping print colours to slots | others |
| Camera stream | stated |
| Temperatures, fans, light, moving and homing axes, files on the printer | stated |
| Read slots, set material and colour, feed, retract, finish, automatic refill, ACE drying | stated |
| Slot numbers with an ACE: rack 0 to 2, then `4 + unit * 4 + slot` | stated, marked unverified |
| Sending a line of G-code, restarting the printer | not possible |

Slot numbers are 0-based here and 1-based in the Home Assistant services.

## If this is ever built

- As a separate server or an optional module that is off by default, so that slicing never needs access to a
  printer.
- Reading and acting kept apart. Starting a print, feeding filament, heating and moving need the person's
  confirmation every time, after showing the file, the plate type, the colours and the slot of each.
- Before a start: printer idle, plate empty (a picture helps, the person decides), material of each slot equal
  to the one sliced for, G-code made for this printer model.
- Credentials stay in memory, never in logs or replies.
- First physical test: upload without printing, then a 10-minute print with somebody next to the printer.

Cheapest useful step: keep cloud mode and let the agent pass the exported G-code to the Home Assistant services.
LAN mode is worth it mainly for the camera and for independence from the cloud.

## Sources

| Project | Licence | Holds |
|---|---|---|
| [Nino6689/anycubic-lan](https://github.com/Nino6689/anycubic-lan) | MIT | The LAN protocol, described |
| [fralapo/kobra-x-mcp](https://github.com/fralapo/kobra-x-mcp) | MIT | An MCP server for the Kobra X over LAN |
| [stribor/anycubic_kobrax](https://github.com/stribor/anycubic_kobrax), [grunna/ha-anycubic-kobra-x-lan](https://github.com/grunna/ha-anycubic-kobra-x-lan) | MIT | Home Assistant over LAN |
| [0xnolanyu/anycubic-mcp](https://github.com/0xnolanyu/anycubic-mcp), [pri-te-sh/anycubic-slicer-mcp](https://github.com/pri-te-sh/anycubic-slicer-mcp) | MIT | Cloud; cloud and LAN |
| [bloodf/kobracontrol](https://github.com/bloodf/kobracontrol), [nathacks/Kobralink](https://github.com/nathacks/Kobralink) | GPL-3.0 | LAN. Read only |
