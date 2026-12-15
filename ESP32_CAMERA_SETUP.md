# Private Wi-Fi camera behind an ESP32 NAT router

A reusable, from-scratch guide. All device addresses, names, MACs, and credentials are placeholders. Nothing in this document requires publishing camera ports to the Internet.

## Goal and scope

```text
Camera on isolated Wi-Fi
        |
ESP32 NAT router -- private main LAN -- authorized client or local NVR
                                               |
                                     optional Tailscale access
```

- Block the camera's ordinary outbound IPv4 Internet traffic.
- Allow local video using RTSP-over-TCP.
- Optionally allow ONVIF camera movement controls.
- Optionally record and browse video through a local Docker NVR.

This is an IPv4/IP-address-based policy, not a complete security audit or protection against actively malicious firmware. See the limitations at the end.

## Quick setup sequence

1. Fill in the address placeholders below.
2. Flash the correct NAT-router firmware; configure uplink/AP Wi-Fi and administration passwords.
3. Stabilize the ESP32 uplink and authorized-client addresses.
4. Provision the camera on the dedicated AP; reserve its address and create its local Camera Account **before blocking Internet**.
5. Enter the ordered `to_ap` rules in section 4, including the final camera Deny.
6. Enter the `to_esp` client allowlist and service-port Deny rules in section 5.
7. Add the ESP32 TCP port mapping in section 6. Do not forward ports on the main router.
8. Test the main-LAN RTSP URL using TCP; verify unauthorized access is denied and camera blocks still register.
9. Optionally add ONVIF controls, then the separate NVR/Tailscale deployment.

The full rule tables and checks follow. Finish the firewall before activating any forwarding.


## 0. Fill in these values

| Placeholder | Meaning |
|---|---|
| `ESP_UPLINK_IP` | ESP32 station/uplink address on the main LAN |
| `AP_IP` | ESP32 access-point gateway address |
| `AP_SUBNET` | Access-point subnet in CIDR notation |
| `CAMERA_IP` | Camera's reserved address on the access-point subnet |
| `CLIENT_IP` | One authorized client or NVR address on the main LAN |
| `DEVICE_SSID` | Dedicated ESP32 access-point Wi-Fi name |

Repeat rules containing `CLIENT_IP` for every authorized client. A minimal NVR deployment needs only the NVR's address in the allowlist.

Use a different subnet for the ESP32 AP than the main LAN or any VPN. The firmware's factory AP defaults are gateway `192.168.4.1` and subnet `192.168.4.0/24`; these are examples, not required values.

Ports used in this guide:

| Service | Camera port | ESP32 uplink port |
|---|---:|---:|
| RTSP over TCP | 554 | 8554 |
| ONVIF over TCP, optional | 2020 | 2020 |

Replace placeholders with actual values when entering settings. Do not enter the placeholder names literally.

## 1. Flash and secure the ESP32

Use **martin-ger/esp32_nat_router**, selecting a firmware build for the actual ESP32 chip. The UI and ACL behavior described here were checked against v2.5.0. Other projects and versions may differ.

- Source: https://github.com/martin-ger/esp32_nat_router
- Web installer: https://martin-ger.github.io/esp32_nat_router/

After flashing:

1. Join the initial setup Wi-Fi and open the setup portal.
2. Configure the ESP32 uplink to join the main router's Wi-Fi.
3. Set a dedicated AP name (`DEVICE_SSID`) and a strong Wi-Fi password.
4. Keep AP NAT enabled. Leave WireGuard disabled for this setup.
5. Set a separate router-administration password on the homepage.
6. Confirm the AP gateway/subnet and note `ESP_UPLINK_IP`.

The portal uses HTTP, not HTTPS. Keep it on trusted networks; never expose it publicly.

## 2. Stabilize the LAN addresses

On the main router, create DHCP reservations for:

- `ESP_UPLINK_IP`, using the ESP32's **station/uplink MAC**.
- Each `CLIENT_IP`, using that client's active main-LAN interface MAC.

Do not confuse the ESP32 station MAC, ESP32 access-point MAC, and camera MAC. The station MAC is shown on the ESP32 configuration page.

On routers with multiple DHCP configuration levels, add the reservation inside the **Static Lease / Address Reservation list**, not by adding another DHCP server. Verify that every saved reservation appears as a separate entry. If Add keeps editing an existing entry, stop and consult the router's model-specific documentation.

If DHCP reservations are unavailable, a manually configured client address is an alternative, but it must be outside the dynamic DHCP pool or explicitly excluded, and checked for conflicts. Do not blindly assign a static address inside the active pool.

After adding reservations, reconnect or renew the affected clients and verify their actual addresses. A saved reservation does not necessarily replace an existing lease immediately.


**Do not configure port forwarding, DMZ, or static routes on the main router for this guide.**

## 3. Provision the camera and local account

Complete initial setup before installing the outbound block:

1. Use the vendor app to connect the camera to `DEVICE_SSID`, not the main Wi-Fi.
2. In the ESP32 **Mappings** page, locate the camera under Connected Clients.
3. Add a DHCP reservation for its MAC and chosen `CAMERA_IP`.
4. In the camera app, create a **local Camera Account** for RTSP/ONVIF. On compatible Tapo models this is under **Camera Settings -> Advanced Settings -> Camera Account**.
5. Use credentials different from the cloud account and router passwords.
6. Disable UPnP and optional diagnostic uploads where available.
7. Complete any other desired initial camera settings.

Initial provisioning or account creation may require Internet access. That is a deliberate privacy trade-off: the camera may contact vendor services during provisioning. Covering the lens does not prevent telemetry or queued uploads.

Before blocking, test from a client joined to `DEVICE_SSID`:

```text
rtsp://CAMERA_IP:554/stream1
```

Open it in a trusted local player such as VLC and enter the local camera credentials when prompted. `stream2` is typically the lower-quality alternative on compatible Tapo cameras. Do not enter camera credentials into public viewing websites.

## 4. Configure the camera-side firewall

Open the ESP32 **Firewall** page. The relevant section is:

**Clients -> ESP (`to_ap`)**

This inspects packets arriving from AP clients before NAT. It covers both packets for the ESP32 itself and packets being routed onward.

Rules are evaluated **top-down, first match wins**. **No match means allow.** Add these rules in the listed order. `IP` means any IPv4 protocol; `*` means any port.

| Order | Protocol | Source | Source port | Destination | Destination port | Action |
|---|---|---|---|---|---|---|
| 1 | UDP | any | 68 | `AP_IP` | 67 | Allow |
| 2 | UDP | any | 68 | `255.255.255.255` | 67 | Allow |
| 3 | IP | `CAMERA_IP` | * | `AP_IP` | * | Deny |
| 4 | IP | `CAMERA_IP` | * | `AP_SUBNET` | * | Allow |
| 5 | UDP | `CAMERA_IP` | * | `224.0.0.251` | 5353 | Allow |
| 6 | UDP | `CAMERA_IP` | * | `239.255.255.250` | 3702 | Allow |
| 7 | UDP | `CAMERA_IP` | * | `255.255.255.255` | 20002 | Allow |
| 8 | TCP | `CAMERA_IP` | 554 | `CLIENT_IP` | * | Allow |
| 9, optional | TCP | `CAMERA_IP` | 2020 | `CLIENT_IP` | * | Allow |
| LAST | IP | `CAMERA_IP` | * | any | * | **Deny** |

Repeat row 8 for every authorized RTSP client. Add/repeat row 9 only if enabling ONVIF.

What these do:

- Rows 1-2 preserve DHCP, including requests before a client has an IP.
- Row 3 blocks camera access to the AP gateway's services, except DHCP allowed above it.
- Row 4 preserves communication within the AP subnet.
- Rows 5-7 preserve common local discovery traffic.
- Rows 8-9 allow camera service traffic back to the authorized LAN endpoints.
- The final deny blocks everything else from the camera, including direct Internet DNS, HTTPS, and external time services.

**Important:** these ACLs are stateless. The service-port exceptions do not prove a packet belongs to an established session. A stateful firewall on the NVR/server should reject unwanted new connections from the ESP32/camera path.

Keep both `from_esp` and `from_ap` unchanged unless a separate policy is needed. A rule matching the camera's original IP in `from_esp` will generally be ineffective after NAT.

## 5. Restrict incoming RTSP access

In **Internet -> ESP (`to_esp`)**, add:

| Order | Protocol | Source | Source port | Destination | Destination port | Action |
|---|---|---|---|---|---|---|
| First, repeat per client | TCP | `CLIENT_IP` | * | `ESP_UPLINK_IP` | 8554 | Allow |
| Optional, repeat per ONVIF client | TCP | `CLIENT_IP` | * | `ESP_UPLINK_IP` | 2020 | Allow |
| After all RTSP allows | TCP | any | * | `ESP_UPLINK_IP` | 8554 | **Deny** |
| Optional, after all ONVIF allows | TCP | any | * | `ESP_UPLINK_IP` | 2020 | **Deny** |

Despite the UI label "Internet", this section also sees traffic arriving from the private main LAN.

Check that no earlier broad Allow rule bypasses these restrictions. The rules above restrict the forwarded services, not every ESP32 service. Protect router administration separately.

## 6. Add ESP32 port mappings

Only after both firewall sections are ready, open **Mappings -> Port Forwarding -> Add Forward**:

| Interface | Protocol | External port | Internal IP | Internal port |
|---|---|---:|---|---:|
| STA / Wi-Fi uplink | TCP | 8554 | `CAMERA_IP` | 554 |
| STA / Wi-Fi uplink, optional | TCP | 2020 | `CAMERA_IP` | 2020 |

Do not add UDP mappings for this recipe. RTSP media must use TCP/interleaved transport.

Again, these are **ESP32 mappings**, not public WAN mappings on the main router.

## 7. Test from the main LAN

Connect an authorized client to the normal main network and open:

```text
rtsp://ESP_UPLINK_IP:8554/stream1
```

Use the local camera account. Force **RTSP-over-TCP** in the player if necessary. With command-line VLC:

```bash
vlc --rtsp-tcp 'rtsp://ESP_UPLINK_IP:8554/stream1'
```

Replace `ESP_UPLINK_IP` first. A plain web browser is not an RTSP player, though some browsers hand the link to an installed player.

Verify:

- Authorized clients can authenticate and see video.
- A non-allowlisted client cannot connect to the forwarded port.
- The correct Allow rules gain hits in `to_esp` and `to_ap`.
- The final camera Deny continues gaining hits when the camera attempts blocked traffic.
- After reconnecting/rebooting, addresses, rules, and mappings remain correct.

A `401 Unauthorized` response to an unauthenticated RTSP request is evidence that the route reaches a protected RTSP service, not that authenticated video playback has been verified. Firewall counters alone are not proof that all possible exfiltration paths are eliminated.

## 8. Optional camera movement controls

**Validation status:** ONVIF/PTZ through these mappings has not been tested in this setup. Treat this section as an implementation and compatibility-check plan.

RTSP carries video/audio. Use **ONVIF** for supported pan/tilt and presets.

Configure the controller with:

- Host: `ESP_UPLINK_IP`
- Port: `2020`
- Credentials: local camera account

Enable the optional rules/mapping above first. Do not rely on automatic discovery across subnets. Test manual movement and the Stop command.

Compatibility is not guaranteed. Some cameras return internal service addresses across NAT, requiring an endpoint override or a revised routing design. Clock drift can also cause ONVIF authentication failures when external time services are blocked; consider a narrowly allowed local time service if supported.

Do not assume proprietary camera settings, the camera's SD-card archive, automatic tracking, or two-way talk will be available through ONVIF.

## 9. Optional Docker NVR and remote viewing

**Validation status:** the Docker NVR and Tailscale viewer deployment has not been implemented or tested here. This is a separate-project plan, not a verified deployment recipe.

For browser viewing, recording, and supported PTZ controls, a suitable starting point is **Frigate with its bundled go2rtc**.

Plan for the separate NVR repository:

1. Pin a stable Docker image version.
2. Pull the RTSP stream through `ESP_UPLINK_IP:8554`, using TCP.
3. Configure ONVIF separately if supported.
4. Persist the configuration, database, and recording storage.
5. Keep real credentials out of Git; protect secret files.
6. Start with AI detection/autotracking disabled and check decoding load.
7. Choose recording retention and verify disk use. Continuous recording uses about **10.8 GB/day per Mbps**, before overhead.
8. Publish only the authenticated web interface to server loopback.
9. Expose that interface privately using **Tailscale Serve HTTPS**, not Funnel.
10. Restrict access with Tailscale policy and application authentication. Do not expose unauthenticated NVR/go2rtc management ports.

Phone/computer addresses no longer need ESP32 rules if they only access the NVR. Allow just the server, so roaming clients use Tailscale device/user identity instead of LAN IP allowlists.

No ESP32 WireGuard configuration or Tailscale subnet route is required for this server-side viewer architecture. Recordings in the NVR are separate from recordings already stored on the camera's SD card.

## Troubleshooting and safe changes

| Symptom | Check |
|---|---|
| Camera account creation says try again | Complete provisioning/account creation before blocking; a deliberate brief Internet window may be necessary. Restore the block afterward. |
| Works on AP Wi-Fi but not main LAN | ESP32 mapping, `to_esp` allowlist, camera `to_ap` service-port exception, and current client IP. |
| Login works but no video | Force RTSP-over-TCP; UDP media is not opened. |
| Access stops after DHCP renewal | A client or uplink IP changed; update the rules or fix stable addressing. |
| New Allow has no effect | It may be below an earlier matching Deny. First match wins. |
| ONVIF fails but RTSP works | Verify port 2020, separate rules/mapping, local credentials, clock, and NAT-returned service addresses. |
| Vendor app says offline | Cloud status does not establish whether local RTSP works. Test the local stream separately. |

**Never use Clear as a connectivity test:** it removes the selected ACL list, and no rules means permissive access.

When inserting a new camera exception into a list that already ends with a Deny, avoid removing that Deny first. **Before starting, check that the list has capacity for every staged Allow plus one replacement Deny.** A fail-closed insertion sequence is:

1. Append the new Allow rule(s) after the existing final Deny; they are initially ineffective.
2. Append a replacement final Deny after those Allow rules.
3. Verify both Deny rules and all new Allow rules are saved.
4. Delete the original Deny. The list compacts, placing the new Allows before the replacement Deny.
5. Recheck the order and counters.

Do not enable Internet access temporarily without an explicit decision. During any such window the camera may send telemetry or queued data. The manual steps in this guide do not provide an automatic re-blocking timer.

## Security limitations and final hardening

- IP allowlists are not device identity. A changed/reassigned or spoofed IP can change who matches a rule; RTSP/ONVIF credentials remain necessary.
- This recipe blocks the camera's configured IPv4 source address. It is not robust against malicious firmware deliberately using a different source address. For a stronger boundary, dedicate the AP to untrusted devices and design a deny-by-default policy for **all** AP ingress, not only one IP.
- These ACLs filter IPv4, not IPv6. Verify IPv6 routing and other paths separately; do not assume the IPv4 rules block them.
- A local viewing app can itself contact the Internet. Blocking the camera does not block the viewer/server from uploading data.
- RTSP/ONVIF on the local network should not be assumed encrypted. Tailscale protects the remote segment, not the camera-to-ESP32 radio link beyond Wi-Fi protection.
- The ESP32 is a resource-constrained router, not a hardened security appliance. Check sustained streaming, power stability, reboot behavior, and administrative access.

## References

- ESP32 NAT Router: https://github.com/martin-ger/esp32_nat_router
- Firewall: https://github.com/martin-ger/esp32_nat_router/wiki/Firewall
- Network/mappings: https://github.com/martin-ger/esp32_nat_router/wiki/WiFi-and-Network
- Camera RTSP/ONVIF: https://www.tapo.com/us/faq/724/
- Frigate cameras/PTZ: https://docs.frigate.video/configuration/cameras/
- Frigate recording: https://docs.frigate.video/configuration/record/
- Tailscale Serve: https://tailscale.com/kb/1312/serve
