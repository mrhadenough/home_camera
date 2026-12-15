# Private camera setup — quick start

Reusable instructions with no personal device names, addresses, MACs, or credentials. This recipe targets **martin-ger/esp32_nat_router v2.5.0**. Full explanations and limitations: [ESP32_CAMERA_SETUP.md](ESP32_CAMERA_SETUP.md).

## 1. Prepare the ESP32

1. Flash the correct chip variant using https://martin-ger.github.io/esp32_nat_router/.
2. Join its setup Wi-Fi and open the setup portal.
3. Configure the uplink connection to the main Wi-Fi.
4. Configure a dedicated AP SSID and strong Wi-Fi password.
5. Set a separate router-administration password.
6. Keep **NAT enabled** and **WireGuard disabled**.
7. Use an AP subnet different from the main LAN and VPN networks.

## 2. Record addresses and make them stable

Replace these placeholders throughout the guide:

| Placeholder | Value to record |
|---|---|
| `ESP_UPLINK_IP` | ESP32 address on the main LAN |
| `AP_IP` | ESP32 AP gateway |
| `AP_SUBNET` | AP network in CIDR notation |
| `CAMERA_IP` | Camera's reserved address on the AP |
| `CLIENT_IP` | Authorized main-LAN client or NVR |

- Main router: reserve `ESP_UPLINK_IP` using the ESP32 **STA/uplink MAC**; reserve each `CLIENT_IP` using that client's active LAN MAC.
- ESP32 **Mappings**: reserve `CAMERA_IP` using the camera MAC after it connects.
- Confirm each reservation is a separate saved entry. If Add edits an existing entry, stop rather than overwrite it.
- Renew/reconnect affected clients and verify their actual addresses before applying IP-specific rules; an old lease may remain active.
- If using static device addresses instead, exclude them from the DHCP pool or choose conflict-free addresses outside it.
- **No main-router port forwarding, DMZ, or static routes are needed.**

## 3. Provision the camera before blocking Internet

1. Use the vendor app to join the camera to the dedicated ESP32 AP.
2. Save its camera-side DHCP reservation as described above.
3. Create its **local Camera Account** for third-party access. On compatible Tapo models: **Camera Settings -> Advanced Settings -> Camera Account**.
4. Use a unique password; disable UPnP and optional diagnostics where available.
5. While a test client is on the ESP32 AP, verify in VLC:

```text
rtsp://CAMERA_IP:554/stream1
```

Enter credentials when prompted. Initial provisioning/account creation may need Internet and can transmit vendor data; finish it before installing the block. The camera account is separate from the cloud account.

## 4. Firewall: Clients -> ESP (`to_ap`)

Open **Firewall** on the ESP32. Add the following **in order**. `IP` = any IPv4 protocol; `*` = any port. Rules use **first match wins; no match allows traffic**.

| Protocol | Source | SPort | Destination | DPort | Action |
|---|---|---|---|---|---|
| UDP | any | 68 | `AP_IP` | 67 | Allow |
| UDP | any | 68 | `255.255.255.255` | 67 | Allow |
| IP | `CAMERA_IP` | * | `AP_IP` | * | Deny |
| IP | `CAMERA_IP` | * | `AP_SUBNET` | * | Allow |
| UDP | `CAMERA_IP` | * | `224.0.0.251` | 5353 | Allow |
| UDP | `CAMERA_IP` | * | `239.255.255.250` | 3702 | Allow |
| UDP | `CAMERA_IP` | * | `255.255.255.255` | 20002 | Allow |
| TCP | `CAMERA_IP` | 554 | `CLIENT_IP` | * | Allow |
| TCP, optional ONVIF | `CAMERA_IP` | 2020 | `CLIENT_IP` | * | Allow |
| **IP — LAST** | `CAMERA_IP` | * | any | * | **Deny** |

Repeat the client service-port Allow rows for every authorized client. Omit ONVIF rows unless needed. The last row is essential: it blocks remaining camera IPv4 traffic, including ordinary Internet access.

Leave `from_esp` and `from_ap` unchanged for this recipe.

## 5. Firewall: Internet -> ESP (`to_esp`)

This also covers incoming traffic from the private main LAN. Add in this order:

| Protocol | Source | SPort | Destination | DPort | Action |
|---|---|---|---|---|---|
| TCP | `CLIENT_IP` | * | `ESP_UPLINK_IP` | 8554 | Allow |
| TCP, optional ONVIF | `CLIENT_IP` | * | `ESP_UPLINK_IP` | 2020 | Allow |
| TCP | any | * | `ESP_UPLINK_IP` | 8554 | **Deny** |
| TCP, optional ONVIF | any | * | `ESP_UPLINK_IP` | 2020 | **Deny** |

Repeat all needed client Allow rows **before** the Deny rows. Ensure no earlier broad Allow bypasses them.

## 6. Add mappings on the ESP32

Open **Mappings -> Port Forwarding -> Add Forward**:

| Interface | Protocol | External port | Internal IP | Internal port |
|---|---|---:|---|---:|
| STA | TCP | 8554 | `CAMERA_IP` | 554 |
| STA, optional ONVIF | TCP | 2020 | `CAMERA_IP` | 2020 |

Activate mappings only after the firewall rules are ready. **Do not add UDP mappings** for this recipe.

## 7. Test access from the main LAN

1. Connect an authorized client to the normal main network.
2. Open in VLC:

```text
rtsp://ESP_UPLINK_IP:8554/stream1
```

3. Enter the local camera credentials and use **RTSP-over-TCP**. If login works but video does not, check the transport setting first.
4. Check that the appropriate firewall Allow counters increase.
5. Verify the camera's final Deny still records blocked attempts.
6. Test that a non-allowlisted client cannot connect.
7. Reboot/reconnect and confirm addresses, mappings, and video still work.

`401 Unauthorized` without credentials means the RTSP service is reachable; it does not verify video playback.

## 8. Optional controls and NVR

**Planning only:** ONVIF/PTZ through these mappings and the Docker NVR/Tailscale deployment have not been tested here. Validate them separately.

- RTSP is for video/audio. Use **ONVIF** for supported pan/tilt and presets.
- Controller endpoint: host `ESP_UPLINK_IP`, port `2020`, local camera credentials.
- Test movement and Stop; ONVIF over NAT and camera-clock issues may require additional work. Proprietary settings and two-way talk are not guaranteed.
- For a browser viewer, recording timeline, and supported PTZ controls, deploy **Frigate with bundled go2rtc** in a separate Docker project.
- Keep secrets out of Git; persist recordings/configuration; set retention. Start without AI detection/autotracking and check resource use.
- Expose only its authenticated UI through loopback plus **Tailscale Serve HTTPS**, not Funnel. Do not publish unauthenticated management ports.
- Prefer allowing only the NVR through the ESP32. Remote clients then use Tailscale identity, not their changing LAN IPs.
- NVR recordings are separate from the camera's existing SD-card archive.

## Keep these safeguards

- **Never click Clear as a connectivity test:** no ACL rules means permissive access.
- A new Allow below an existing matching Deny does nothing. See the full guide for a fail-closed insertion procedure.
- ACLs are **stateless**: service-port allowances are not established-session-only filtering. Use a stateful firewall on the server.
- This recipe filters a configured **IPv4 address**, not MAC identity. Address spoofing and IPv6 need separate hardening before treating it as a strong security boundary.
- A viewer or NVR can itself upload data; the camera block does not restrict those applications.
- Camera Internet access must not be re-enabled casually; queued uploads can occur during any temporary opening.
