"""Try to create ONE Oracle Always Free A1 VM. Run by GitHub Actions every 5 min.
Exit codes: 0 = keep trying, 10 = done (VM exists/created) or fatal -> workflow disables itself."""
import os, sys, time, json, urllib.request, urllib.parse
import oci

E = os.environ
cfg = {"user": E["OCI_USER"], "tenancy": E["OCI_TENANCY"], "fingerprint": E["OCI_FINGERPRINT"],
       "key_content": E["OCI_KEY"], "region": E.get("OCI_REGION", "ap-singapore-1")}
T = cfg["tenancy"]
compute = oci.core.ComputeClient(cfg)
net = oci.core.VirtualNetworkClient(cfg)

def tg(text):
    try:
        data = urllib.parse.urlencode({"chat_id": E["TELEGRAM_CHAT"], "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{E['TELEGRAM_TOKEN']}/sendMessage", data, timeout=30)
    except Exception as ex:
        print("telegram failed:", type(ex).__name__)

def live_instances():
    return [i for i in compute.list_instances(T).data if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]

def public_ip(inst_id):
    for _ in range(30):  # up to ~5 min
        inst = compute.get_instance(inst_id).data
        if inst.lifecycle_state == "RUNNING":
            for a in compute.list_vnic_attachments(T, instance_id=inst_id).data:
                ip = net.get_vnic(a.vnic_id).data.public_ip
                if ip:
                    return ip
        time.sleep(10)
    return "(not assigned yet - check console)"

ROUND = 0

def one_round():
    """Return 10 if done (VM exists/created or fatal error), else 0."""
    existing = live_instances()
    if existing:
        i = existing[0]
        print("instance already exists -> done")
        tg(f"ℹ️ Oracle VM already exists ({i.display_name}, {i.lifecycle_state}). Retry stopped.\nIP: {public_ip(i.id)}")
        return 10

    ssh_key = E["SSH_PUBKEY"]
    # Always Free A1 = 2 OCPU / 12 GB total since 2026-06-15. One size per round, alternating,
    # because a 2nd launch 15 s after the 1st always got 429 TooManyRequests.
    global ROUND
    ROUND += 1
    for ocpus, mem in (((2, 12),) if ROUND % 2 else ((1, 6),)):
        details = oci.core.models.LaunchInstanceDetails(
            compartment_id=T, availability_domain=E["OCI_AD"], display_name="oracle-vm",
            shape="VM.Standard.A1.Flex",
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpus, memory_in_gbs=mem),
            source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=E["OCI_IMAGE"], boot_volume_size_in_gbs=200),
            create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=E["OCI_SUBNET"], assign_public_ip=True),
            metadata={"ssh_authorized_keys": ssh_key})
        try:
            inst = compute.launch_instance(details).data
        except oci.exceptions.ServiceError as ex:
            transient = ex.status in (429, 500, 502, 503, 504) or "capacity" in (ex.message or "").lower()
            print(f"{ocpus}/{mem}: {ex.status} {ex.code} {ex.message}")
            if not transient:
                tg(f"⚠️ Oracle retry stopped on an unexpected error: {ex.status} {ex.code} {ex.message}")
                return 10
            time.sleep(15)
            continue
        except Exception as ex:  # network blips -> try again next run
            print(f"{ocpus}/{mem}: {type(ex).__name__}")
            return 0
        print(f"SUCCESS {ocpus}/{mem}")
        tg(f"✅ Oracle VM created! {ocpus} OCPU / {mem} GB, 200 GB disk.\nPublic IP: {public_ip(inst.id)}\nLogin: ssh ubuntu@<IP> (key ~/oracle-vm/oracle_vm_ed25519)")
        return 10
    print(time.strftime("%H:%M"), "no capacity this round")
    return 0

deadline = time.time() + float(E.get("LOOP_MINUTES", "0")) * 60
while True:
    try:
        rc = one_round()
    except Exception as ex:  # any API/network blip -> next round
        print("round error:", type(ex).__name__); rc = 0
    if rc == 10 or time.time() + 150 > deadline:
        sys.exit(rc)
    time.sleep(120)
