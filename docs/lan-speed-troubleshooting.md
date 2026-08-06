# Troubleshooting LAN ethernet speed (is your local network the bottleneck?)

A field guide for the case where a monitored host reports far lower internet speed than
the connection actually delivers — because a link *inside your own LAN* is capped, not
the ISP. Written from a real case on this network:

- **Symptom:** the speed-test service (`speedtest_stats.py`) on the monitoring host
  peaks at **~90 Mbps down**, consistently.
- **But:** the Eero, wired directly to the CM1000 modem, reports **~188 Mbps down**.
- **Plan:** Comcast Business Internet Essential, rated **150 / 35 Mbps**.

The gap is not the ISP. Something between the Eero and the monitoring host is running at
**100 Mbps (Fast Ethernet)**.

## The tell: ~90 Mbps is the 100BASE-TX signature

A 100 Mbps ethernet link carries 100 Mbit/s at the physical layer; after
Ethernet/IP/TCP overhead, real-world TCP goodput tops out at **~94 Mbps**. So a hard,
repeatable ceiling in the low 90s almost always means **one link in the path negotiated
100M instead of 1000M** — a single bad cable, a 100M port, or a switch uplink.

For reference:

| Link type | Line rate | Realistic TCP goodput |
|---|---|---|
| Fast Ethernet (100BASE-TX) | 100 Mbit/s | ~94 Mbps |
| Gigabit (1000BASE-T) | 1000 Mbit/s | ~940 Mbps |

## Why this matters for the dashboard

The speed-test service measures the path **host → LAN → Eero → modem → internet**. If any
LAN hop is 100M, the "Internet Reliability" dashboard shows ~90 Mbps and *looks like ISP
under-delivery* — but it's a home-LAN cap. **Fix the LAN first; don't open an ISP ticket
on capped numbers.** Once the LAN is clean gigabit end-to-end, the dashboard finally
reflects true ISP delivery.

## Topology on this network

```
CM1000 modem ── Eero (base) ── [gigabit switch] ── monitoring host (enp3s0f0)
                    │
              (Eero shows ~188 Mbps here, wired to the modem)
```

The suspect is the segment(s) between the Eero and the host: the switch, its uplink to
the Eero, or any cable on that run.

## Step 1 — Check each link's *negotiated* speed (30 seconds)

On the monitoring host, ask the NIC what it actually negotiated:

```bash
sudo ethtool enp3s0f0 | grep -E "Speed|Duplex"
# Want:  Speed: 1000Mb/s   Duplex: Full
# A "Speed: 100Mb/s" here means THIS link (host <-> switch) is the 100M one.
```

Also check for physical-layer errors (a marginal cable can link at 1G but throw errors
that crush throughput):

```bash
sudo ethtool -S enp3s0f0 | grep -iE "err|drop|crc"
# rx_fcs_errors / rx_crc_errors should be 0.  (rx "dropped" in ifconfig is usually
# benign multicast the host discarded, not a fault.)
```

> On this network, `ethtool` already showed **1000Mb/s, full duplex, 0 FCS errors** — so
> the host↔switch link is genuinely gigabit and clean. That points the finger *downstream*
> of the switch (the switch↔Eero uplink or a cable on that hop), not at the host's NIC.

If a switch is managed, check its web UI for the negotiated speed on **both** the host
port and the uplink port. Most home switches are unmanaged — use the LED method in Step 4.

## Step 2 — Measure real LAN throughput with iperf3 (the definitive test)

A speed test goes out to the internet, so it can't tell you *where* the cap is. `iperf3`
measures raw throughput **between two hosts on your LAN**, isolating the LAN completely —
no internet involved.

```bash
# Install on the monitoring host and on a second LAN device
sudo apt install iperf3          # Debian/Ubuntu/Mint
# macOS second host:  brew install iperf3
```

On **one** host (the "server"):
```bash
iperf3 -s
```
On the **other** host (the "client"), using the server's LAN IP:
```bash
iperf3 -c <server-ip> -t 15       # client -> server
iperf3 -c <server-ip> -t 15 -R    # reverse: server -> client (test both directions)
```

Read the `Bitrate` column of the summary line:

| iperf3 result | Meaning |
|---|---|
| **~940 Mbit/s** | that segment is true gigabit |
| **~94 Mbit/s** | a 100M link is in that path — you found the cap |
| something in between / erratic | a marginal cable or duplex mismatch — reseat/replace and retest |

## Step 3 — Localize which hop is 100M

Run iperf3 across shrinking segments until the number changes:

| Test | Server ↔ Client | If it caps ~94M |
|---|---|---|
| **A** | host ↔ another device on the **same switch** | the host's cable/port or the switch itself is 100M |
| **B** | host ↔ a device wired **directly to the base Eero** | and A was ~940M → the **switch↔Eero uplink** (cable or port) is the 100M link |

The hop where the number drops from ~940 to ~94 is the culprit.

## Step 4 — Physical checks (often faster than iperf3)

1. **Switch link/speed LEDs.** Most gigabit switches indicate speed by color or a second
   LED — commonly **green/blue = 1G, amber/off = 100M**. Check the host's port **and the
   uplink port to the Eero**. (Consult the switch's manual for its LED legend.)
2. **The uplink cable — the #1 cause.** A **Cat5 (not Cat5e), or a damaged / kinked /
   over-long cable, may wire only 2 of the 4 pairs**, which forces 100M. Swap the
   switch↔Eero cable for a known-good **Cat5e or Cat6** and retest. Do the same for the
   host's cable.
3. **Ports.** Confirm the run lands on a **gigabit** port at each end. Some Eero models
   mix a 1G and a 2.5G/WAN port; make sure you're not on an oddball port. Try a different
   switch port — a single failed port can drop to 100M.
4. **Reseat everything.** Unplug/replug both ends of each cable; a partially-seated RJ45
   is a classic 100M/erratic cause.

## Common causes, ranked

1. **A single bad or under-spec cable** (Cat5 / damaged) on the switch↔Eero uplink. Most
   common by far.
2. **A 100M switch port** (or a cheap switch with mixed-speed ports).
3. **Duplex mismatch** (rare with modern auto-neg) — shows as low throughput + errors in
   `ethtool -S`.
4. **A failing NIC/port** that auto-negotiates down to 100M.

## Once it's gigabit end-to-end

- Re-run the speed test: `python3 src/speedtest_stats.py --config src/speedtest_config.ini --debug`
- You should see download jump from ~90 to **~180+ Mbps** (Comcast over-provisions the
  "150" tier), matching what the Eero reports at the modem.
- *Now* the "Internet Reliability" dashboard is measuring true ISP delivery — if it's
  still short of rated after this, that's a legitimate ISP conversation.

## Quick reference

```bash
# Negotiated link speed of a NIC
sudo ethtool <iface> | grep -E "Speed|Duplex"

# Physical-layer error counters
sudo ethtool -S <iface> | grep -iE "err|drop|crc"

# LAN throughput, no internet (server on one host, client on the other)
iperf3 -s                              # host A
iperf3 -c <A-ip> -t 15                 # host B  (add -R for the reverse direction)
```
