#!/usr/bin/python3
# The firewall table modem_guard in a real kernel: phone, network and clients are network namespaces
# inside an own user namespace (no root, nothing of this computer changes). Skipped where that is not allowed.
import contextlib
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
import sit  # noqa: E402

# "phone" is the outer namespace. The main table is the relevant part of Alpine's and postmarketOS's rules
# (forward policy drop, 51_hotspot.nft, 51_usb_inet.nft), the nat table is NetworkManager's.
MAIN = """
table inet filter {
	chain forward {
		type filter hook forward priority filter; policy drop;
		iifname { "wlan*", "usb*" } accept
		ct state { established, related } accept
	}
}
table ip nm-shared-wlan1 {
	chain nat_postrouting {
		type nat hook postrouting priority srcnat; policy accept;
		ip saddr 10.42.0.0/24 ip daddr != 10.42.0.0/24 masquerade
	}
}
"""
LINKS = (  # interface of the phone, namespace, address of the phone, address of the other side
    ("rmnet0", "net", "198.51.100.1/24", "198.51.100.2/24", "2001:db8:1::1/64", "2001:db8:1::2/64"),
    ("wlan1", "client", "10.42.0.1/24", "10.42.0.2/24", "2001:db8:2::1/64", "2001:db8:2::2/64"),
    ("wlan0", "foreign", "203.0.113.1/24", "203.0.113.2/24", "2001:db8:3::1/64", "2001:db8:3::2/64"),
)


def sh(*a, input=None):
    subprocess.run(a, input=input, text=True, check=True, capture_output=True)


def reach(ns, target, source=None):
    a = ["ip", "netns", "exec", ns] if ns else []
    a += ["python3", "-I", "-c", """
import socket, sys
host, src = sys.argv[1], sys.argv[2]
s = socket.create_connection((host, 80), 0.6, (src, 0) if src else None)
print(s.recv(100).decode(), s.getsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG))
""", target, source or ""]
    r = subprocess.run(a, capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else None


@contextlib.contextmanager
def counted(match):
    """packets leaving the phone that match, in the last chain of all"""
    sh("nft", "-f", "-", input="table inet look { counter hit { }; chain c { type filter hook postrouting priority 300; "
                               "%s counter name hit; }; }" % match)
    hits = []
    try:
        yield hits
        out = subprocess.run(["nft", "list", "counter", "inet", "look", "hit"], capture_output=True, text=True, check=True).stdout
        hits.append(int(out.split("packets ")[1].split()[0]))
    finally:
        sh("nft", "delete", "table", "inet", "look")


SERVER = """
import socket
s = socket.create_server(("::", 80), family=socket.AF_INET6, dualstack_ipv6=True)
print("ready", flush=True)
while True:
    c, a = s.accept()
    c.sendall(a[0].replace("::ffff:", "").encode())
    c.close()
"""


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        sh("mount", "-t", "tmpfs", "tmpfs", "/run")
        for dev, ns, a, b, a6, b6 in LINKS:
            sh("ip", "netns", "add", ns)
            sh("ip", "link", "add", dev, "type", "veth", "peer", "name", "eth0", "netns", ns)
            sh("ip", "addr", "add", a, "dev", dev)
            sh("ip", "addr", "add", a6, "dev", dev, "nodad")
            sh("ip", "link", "set", dev, "up")
            for c in (["addr", "add", b, "dev", "eth0"], ["addr", "add", b6, "dev", "eth0", "nodad"],
                      ["link", "set", "eth0", "up"], ["link", "set", "lo", "up"],
                      ["route", "add", "default", "via", a.split("/")[0]],
                      ["-6", "route", "add", "default", "via", a6.split("/")[0]]):
                sh("ip", "-n", ns, *c)
        sh("ip", "-n", "foreign", "addr", "add", "10.42.0.77/32", "dev", "lo")   # forged address of a client
        sh("ip", "link", "set", "rmnet0", "mtu", "1300")
        for k in ("ipv4/ip_forward", "ipv6/conf/all/forwarding"):
            with open("/proc/sys/net/" + k, "w") as f:
                f.write("1")
        sh("nft", "-f", "-", input=MAIN)
        for ns in ("net", "client", None):
            p = subprocess.Popen((["ip", "netns", "exec", ns] if ns else []) + ["python3", "-I", "-c", SERVER],
                                 stdout=subprocess.PIPE, text=True)
            cls.servers.append(p)
            p.stdout.readline()

    @classmethod
    def tearDownClass(cls):
        for p in cls.servers:
            p.kill()
            p.wait()
            p.stdout.close()

    def setUp(self):
        for _ in range(2):  # loading it again must work, the service does so at every connection
            sh("nft", "-f", "-", input=sit.GUARD_RULES)

    def test_client_goes_out_with_the_address_of_the_phone(self):
        self.assertEqual(reach("client", "198.51.100.2")[0], "198.51.100.1")

    def test_segment_size_follows_the_mobile_mtu(self):
        # the client's own MTU is 1500; what the server may send is limited by the clamped SYN
        with counted("oifname rmnet0 tcp option maxseg size 1260") as hits:
            self.assertIsNotNone(reach("client", "198.51.100.2"))
        self.assertGreater(hits[0], 0)

    def test_nothing_comes_in_from_the_network(self):
        sh("ip", "-n", "net", "route", "replace", "10.42.0.0/24", "via", "198.51.100.1")
        self.assertIsNone(reach("net", "10.42.0.2"))
        self.assertIsNone(reach("net", "198.51.100.1"))
        self.assertIsNone(reach("net", "2001:db8:2::2"))
        self.assertIsNone(reach("net", "2001:db8:1::1"))

    def test_foreign_wifi_cannot_use_the_mobile_connection(self):
        sh("ip", "-n", "net", "route", "replace", "203.0.113.0/24", "via", "198.51.100.1")
        self.assertIsNone(reach("foreign", "198.51.100.2"))
        with counted("oifname rmnet0 iifname wlan0") as hits:   # not even the first packet leaves
            self.assertIsNone(reach("foreign", "198.51.100.2", "10.42.0.77"))
        self.assertEqual(hits[0], 0)

    def test_ipv6_of_clients_stays_closed(self):
        self.assertIsNone(reach("client", "2001:db8:1::2"))

    def test_phone_itself_and_client_to_phone(self):
        self.assertIsNotNone(reach(None, "198.51.100.2"))
        self.assertIsNotNone(reach("client", "10.42.0.1"))

    def test_test_setup_lets_blocked_cases_through_without_the_guard(self):
        sh("nft", "delete", "table", "inet", "modem_guard")
        sh("ip", "-n", "net", "route", "replace", "203.0.113.0/24", "via", "198.51.100.1")
        self.assertIsNotNone(reach("foreign", "198.51.100.2"))
        self.assertIsNotNone(reach("client", "2001:db8:1::2"))
        self.assertIsNotNone(reach("net", "198.51.100.1"))


if __name__ == "__main__":
    if os.environ.get("GUARD_TEST_NS") != "1":
        probe = subprocess.run(["unshare", "-rnm", "sh", "-c", "mount -t tmpfs tmpfs /run && ip netns add t && nft list ruleset"],
                               capture_output=True) if all(
            subprocess.run(["sh", "-c", "command -v " + x], capture_output=True).returncode == 0 for x in ("unshare", "ip", "nft")) else None
        if probe is None or probe.returncode:
            print("skipped: no user namespaces, ip or nft here")
            sys.exit(0)
        os.environ["GUARD_TEST_NS"] = "1"
        os.execvp("unshare", ["unshare", "-rnm", sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
    unittest.main()
