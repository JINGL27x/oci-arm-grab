# -*- coding: utf-8 -*-
"""
甲骨文免费 ARM 抢机 · 单次版(GitHub Actions 用)

和桌面版的区别:跑一次就退出,不循环、不等下一轮。
  - 账户里已有 A1 实例(含创建中)  -> 打印状态,退出,不重复抢
  - 没有                            -> 3 个可用性域 × 2 种规格各打一次,
                                       然后每 2 分钟重来,一次运行连打 5 轮(≈10 分钟)
  - 抢到                            -> 等开机、取公网 IP,写入 result.txt 供 workflow 开 Issue
  - 全都没容量                      -> 打印原因,exit 0(下一轮由 GitHub 定时触发)

退出码:
  0  正常(没容量 / 已有实例 / 抢到了)
  2  配置或鉴权有问题,需要人去看(Secrets 填错、密钥失效、权限不足)

凭据来自 ~/.oci/config 和 ~/.oci/oci_api_key.pem,由 workflow 从 Secrets 还原。
"""

import os
import sys
import time
from datetime import datetime

import oci

SHAPE = "VM.Standard.A1.Flex"
SPECS = [(2, 12), (1, 6)]          # (OCPU, 内存 GB),先大后小
BOOT_VOLUME_GB = 200               # 免费存储上限,别调大
FREE_BLOCK_STORAGE_GB = 200        # 始终免费块存储总量(引导卷也算在里面)
MIN_BOOT_GB = 50                   # 再小就没法用了
INSTANCE_NAME = "arm-main"
ATTEMPT_GAP_SECONDS = 20           # 两次尝试之间的间隔
ROUND_GAP_SECONDS = 120            # 每一轮开始的间隔(要的 2 分钟频率)
MAX_ROUNDS = 5                     # 一次运行最多打几轮(5 × 2 分钟 ≈ 10 分钟)
MAX_RUNTIME_SECONDS = 570          # 时间预算,超了就不再开新一轮(防止 job 超时被杀)
WAIT_RUNNING_ROUNDS = 20           # 等开机:20 × 15 秒 = 5 分钟
RESULT_FILE = os.environ.get("RESULT_FILE", "result.txt")

EXIT_OK = 0
EXIT_CONFIG = 2

# 这些错误码说明"不是没容量,是配置/权限不对",要让工作流红掉提醒人
FATAL_CODES = {
    "NotAuthenticated",
    "NotAuthorizedOrNotFound",
    "NotAuthorized",
    "InvalidParameter",
    "MissingParameter",
    "CannotParseRequest",
    "InvalidConfig",
}


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def die_config(msg):
    print(f"[配置错误] {msg}", file=sys.stderr, flush=True)
    sys.exit(EXIT_CONFIG)


def is_fatal(e):
    """ServiceError 是否属于'需要人处理'而不是'没容量'。"""
    if getattr(e, "status", None) in (401, 403, 404):
        return True
    return getattr(e, "code", "") in FATAL_CODES


def get_public_ip(compute, vn, compartment_id, instance_id):
    """拿实例第一块已挂载网卡的公网 IP,拿不到返回空串。"""
    atts = compute.list_vnic_attachments(
        compartment_id=compartment_id, instance_id=instance_id).data
    for a in atts:
        if a.lifecycle_state != "ATTACHED":
            continue
        vnic = vn.get_vnic(a.vnic_id).data
        if vnic.public_ip:
            return vnic.public_ip
    return ""


def wait_available(get_fn, rid, kind):
    for _ in range(60):
        obj = get_fn(rid).data
        if obj.lifecycle_state == "AVAILABLE":
            return obj
        time.sleep(5)
    raise RuntimeError(f"{kind} 等待超时")


def find_or_create_subnet(vn, compartment_id):
    """找一个现成的公共子网;没有就整套新建 VCN + 互联网网关 + 公共子网。"""
    subs = oci.pagination.list_call_get_all_results(
        vn.list_subnets, compartment_id=compartment_id).data
    for s in subs:
        if s.lifecycle_state == "AVAILABLE" and not s.prohibit_public_ip_on_vnic:
            log(f"使用现有公共子网:{s.display_name}")
            return s.id

    log("没找到现成公共子网,新建一套网络(VCN + 网关 + 子网)...")
    vcn = vn.create_vcn(oci.core.models.CreateVcnDetails(
        cidr_block="10.0.0.0/16", compartment_id=compartment_id,
        display_name="vcn-grab")).data
    vcn = wait_available(vn.get_vcn, vcn.id, "VCN")
    ig = vn.create_internet_gateway(oci.core.models.CreateInternetGatewayDetails(
        compartment_id=compartment_id, vcn_id=vcn.id, is_enabled=True)).data
    rt = vn.get_route_table(vcn.default_route_table_id).data
    vn.update_route_table(rt.id, oci.core.models.UpdateRouteTableDetails(
        route_rules=[oci.core.models.RouteRule(
            network_entity_id=ig.id, destination="0.0.0.0/0",
            destination_type="CIDR_BLOCK")]))
    subnet = vn.create_subnet(oci.core.models.CreateSubnetDetails(
        compartment_id=compartment_id, vcn_id=vcn.id,
        cidr_block="10.0.0.0/24", display_name="subnet-grab",
        prohibit_public_ip_on_vnic=False)).data
    subnet = wait_available(vn.get_subnet, subnet.id, "子网")
    log("网络建好了")
    return subnet.id


def find_ubuntu_image(compute, compartment_id):
    imgs = oci.pagination.list_call_get_all_results(
        compute.list_images,
        compartment_id=compartment_id,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
    if not imgs:
        die_config("没找到 Ubuntu 24.04 的 ARM 映像,检查区域是否正确")
    log(f"使用映像:{imgs[0].display_name}")
    return imgs[0].id


def report_success(compute, vn, compartment_id, inst, ad, ocpus, mem):
    """等开机、取 IP、把结果写进 result.txt。"""
    log("    等实例进入 RUNNING(最多 5 分钟)...")
    state = inst.lifecycle_state
    ip = ""
    for i in range(WAIT_RUNNING_ROUNDS):
        try:
            inst = compute.get_instance(inst.id).data
            state = inst.lifecycle_state
        except Exception as e:
            log(f"    查询状态失败({type(e).__name__}),继续等")
        if state == "RUNNING":
            try:
                ip = get_public_ip(compute, vn, compartment_id, inst.id)
            except Exception as e:
                log(f"    取 IP 失败({type(e).__name__}),过一会儿再试")
            if ip:
                break
        if state in ("TERMINATED", "TERMINATING"):
            log("    实例被回收了,状态 " + state)
            break
        time.sleep(15)

    lines = [
        f"INSTANCE_ID={inst.id}",
        f"DISPLAY_NAME={inst.display_name}",
        f"SHAPE={SHAPE}",
        f"SPEC={ocpus} OCPU / {mem} GB",
        f"AD={ad}",
        f"STATE={state}",
        f"PUBLIC_IP={ip}",
    ]
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    if ip:
        log(f"    公网 IP:{ip}")
    else:
        log("    IP 还没分配出来,先去控制台看")
    log(f"    结果已写入 {RESULT_FILE}")


def plan_boot_volume(bs, compartment_id):
    """按免费存储额度算这次引导卷能开多大。超额就拒绝创建,绝不开出收费资源。"""
    used = 0
    for lister in (bs.list_boot_volumes, bs.list_volumes):
        for v in oci.pagination.list_call_get_all_results(
                lister, compartment_id=compartment_id).data:
            if v.lifecycle_state not in ("TERMINATED", "TERMINATING"):
                used += v.size_in_gbs
    left = FREE_BLOCK_STORAGE_GB - used
    log(f"块存储已用 {used} GB,免费额度还剩 {left} GB")
    if left < MIN_BOOT_GB:
        die_config(f"免费存储额度只剩 {left} GB,不够开机。为免产生费用,拒绝创建,"
                   f"请先去控制台清理没用的磁盘")
    return min(BOOT_VOLUME_GB, left)


def launch_once(compute, compartment_id, ad, ocpus, mem,
                image_id, subnet_id, ssh_key, boot_gb):
    """打一发创建请求。返回 ('ok', 实例) / ('stop', None) / ('retry', None)。"""
    try:
        resp = compute.launch_instance(oci.core.models.LaunchInstanceDetails(
            compartment_id=compartment_id,
            availability_domain=ad,
            shape=SHAPE,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                ocpus=ocpus, memory_in_gbs=mem),
            source_details=oci.core.models.InstanceSourceViaImageDetails(
                image_id=image_id,
                boot_volume_size_in_gbs=boot_gb),
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=subnet_id, assign_public_ip=True),
            metadata={"ssh_authorized_keys": ssh_key},
            display_name=INSTANCE_NAME))
        return "ok", resp.data
    except oci.exceptions.ServiceError as e:
        if e.code in ("LimitExceeded", "QuotaExceeded"):
            log(f"    额度已满({e.code}):可能已有实例或免费额度用尽")
            return "stop", None
        if is_fatal(e):
            die_config(f"创建请求被拒({e.status} {e.code}):{e.message}")
        log(f"    没容量({e.code})")
        return "retry", None
    except (oci.exceptions.RequestException,
            oci.exceptions.ConnectTimeout,
            oci.exceptions.ReadTimeout) as e:
        log(f"    网络异常({type(e).__name__}),这一发没打中")
        return "retry", None


def main():
    config_path = os.path.expanduser(
        os.environ.get("OCI_CONFIG_FILE", "~/.oci/config"))
    ssh_pub_path = os.path.expanduser(
        os.environ.get("OCI_SSH_PUB_PATH", "~/.oci/vm_key.pub"))

    if not os.path.isfile(config_path):
        die_config(f"找不到 {config_path}")
    if not os.path.isfile(ssh_pub_path):
        die_config(f"找不到 SSH 公钥 {ssh_pub_path}")

    with open(ssh_pub_path, "r", encoding="utf-8") as f:
        ssh_key = f.read().strip()
    if not ssh_key.startswith(("ssh-rsa", "ssh-ed25519")):
        die_config("SSH 公钥内容不像公钥(应以 ssh-rsa 或 ssh-ed25519 开头)")

    try:
        cfg = oci.config.from_file(config_path)
        oci.config.validate_config(cfg)
    except Exception as e:
        die_config(f"OCI 配置读取失败:{e}")

    compartment_id = os.environ.get("OCI_COMPARTMENT_ID", "").strip() \
        or cfg["tenancy"]
    region = cfg.get("region", "?")
    log(f"区域 {region} · compartment {compartment_id[:28]}...(已截断)")

    identity = oci.identity.IdentityClient(cfg)
    compute = oci.core.ComputeClient(cfg)
    vn = oci.core.VirtualNetworkClient(cfg)
    bs = oci.core.BlockstorageClient(cfg)

    # ---------- 1. 先看有没有 A1 实例 ----------
    try:
        instances = oci.pagination.list_call_get_all_results(
            compute.list_instances, compartment_id=compartment_id).data
    except oci.exceptions.ServiceError as e:
        if is_fatal(e):
            die_config(f"列实例被拒({e.status} {e.code}):{e.message}")
        raise

    existing = [i for i in instances
                if i.shape == SHAPE
                and i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    if existing:
        inst = existing[0]
        log(f"账户里已经有 A1 实例:{inst.display_name} · 状态 {inst.lifecycle_state}")
        try:
            ip = get_public_ip(compute, vn, compartment_id, inst.id)
        except Exception as e:
            log(f"取 IP 失败({type(e).__name__})")
            ip = ""
        log(f"公网 IP:{ip or '还没分配,去控制台看'}")
        log("不用抢,本次直接退出")
        return EXIT_OK

    # ---------- 2. 准备网络和映像 ----------
    try:
        ads = [ad.name for ad in
               identity.list_availability_domains(compartment_id).data]
        subnet_id = find_or_create_subnet(vn, compartment_id)
        image_id = find_ubuntu_image(compute, compartment_id)
        boot_gb = plan_boot_volume(bs, compartment_id)
    except oci.exceptions.ServiceError as e:
        if is_fatal(e):
            die_config(f"准备网络/映像时被拒({e.status} {e.code}):{e.message}")
        raise
    except RuntimeError as e:
        print(f"[准备失败] {e}", file=sys.stderr, flush=True)
        return EXIT_OK

    log(f"可用性域:{', '.join(ads)}")
    log(f"每轮 {len(ads) * len(SPECS)} 发(AD × 规格各一次),"
        f"每 {ROUND_GAP_SECONDS} 秒一轮,本次最多 {MAX_ROUNDS} 轮")

    # ---------- 3. 一轮一轮打 ----------
    started = time.monotonic()
    for round_no in range(1, MAX_ROUNDS + 1):
        if round_no > 1 and time.monotonic() - started > MAX_RUNTIME_SECONDS:
            log(f"已经跑了 {int(time.monotonic() - started)} 秒,到时间预算,收工")
            break

        round_start = time.monotonic()
        log(f"===== 第 {round_no}/{MAX_ROUNDS} 轮 =====")

        attempt = 0
        total = len(ads) * len(SPECS)
        for ocpus, mem in SPECS:
            for ad in ads:
                attempt += 1
                log(f"[{round_no}-{attempt}/{total}] {ad} · {ocpus} 核 {mem} GB")
                status, inst = launch_once(compute, compartment_id, ad, ocpus, mem,
                                           image_id, subnet_id, ssh_key, boot_gb)
                if status == "ok":
                    log(f"    抢到了!实例 {inst.display_name} · {inst.lifecycle_state}")
                    log(f"    实例 OCID:{inst.id}")
                    report_success(compute, vn, compartment_id, inst, ad, ocpus, mem)
                    return EXIT_OK
                if status == "stop":
                    log("    本次停止,不继续试。去控制台确认一下")
                    return EXIT_OK
                if attempt < total:
                    time.sleep(ATTEMPT_GAP_SECONDS)

        if round_no == MAX_ROUNDS:
            break
        elapsed = time.monotonic() - round_start
        wait = int(max(0, ROUND_GAP_SECONDS - elapsed))
        log(f"第 {round_no} 轮全没容量,{wait} 秒后进下一轮")
        time.sleep(wait)

    log("本次运行结束(exit 0),等下一次定时")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
