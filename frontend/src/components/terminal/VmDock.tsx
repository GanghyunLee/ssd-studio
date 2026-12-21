import { useEffect, useState } from "react";
import type { VmStatus, VmTarget } from "../../api";
import { useStudioEvents } from "../../state/events";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";

const VM_POLL_INTERVAL_MS = 5_000;

const STATE_BADGES = {
  stopped: { label: "정지됨", tone: "subtle" },
  running: { label: "실행 중", tone: "success" },
  unknown: { label: "상태 확인 불가", tone: "warning" },
} as const;

const OPERATION_ERRORS = {
  start: "가상 머신을 시작하지 못했습니다",
  stop: "가상 머신의 전원을 끄지 못했습니다",
  console: "시리얼 콘솔을 열지 못했습니다",
} as const;

type Operation = keyof typeof OPERATION_ERRORS;

interface StatusResult {
  targetId: string;
  status: VmStatus | null;
  error: unknown;
}

function verifyTarget(status: VmStatus, targetId: string): VmStatus {
  if (status.environment_id !== targetId) {
    throw new Error("선택한 실행 대상의 상태를 받지 못했습니다.");
  }
  return status;
}

export function VmDock({
  active,
  onOpenConsole,
}: {
  active: boolean;
  onOpenConsole: (targetId: string, vmId: string) => Promise<void>;
}) {
  const api = useApi();
  const targets = useResource(active ? "vm-targets" : null, (signal) => api.listVmTargets(signal));
  useStudioEvents(["environments_changed"], targets.reload);
  const [selectedTarget, setSelectedTarget] = useState<VmTarget | null>(null);
  const [selectedImage, setSelectedImage] = useState("");
  const [result, setResult] = useState<StatusResult | null>(null);
  const [checking, setChecking] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [operation, setOperation] = useState<Operation | null>(null);
  const [operationError, setOperationError] = useState<{ title: string; error: unknown } | null>(null);
  const [stopVmId, setStopVmId] = useState<string | null>(null);
  const target = targets.data?.find(({ id, target_version }) =>
    id === selectedTarget?.id && target_version === selectedTarget.target_version
  );
  const targetId = target?.id;

  useEffect(() => {
    if (!active || !targetId || operation) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;

    // Keep the last verified VM usable during background polling. The host checks
    // its UUID under the lifecycle lock before attaching a console or powering off.
    setChecking(true);
    async function checkStatus(id: string) {
      try {
        const status = verifyTarget(await api.getVmStatus(id, signal), id);
        if (!signal.aborted) setResult({ targetId: id, status, error: null });
      } catch (error) {
        if (!signal.aborted) setResult({ targetId: id, status: null, error });
      } finally {
        if (!signal.aborted) {
          setChecking(false);
          timer = setTimeout(() => void checkStatus(id), VM_POLL_INTERVAL_MS);
        }
      }
    }

    void checkStatus(targetId);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [active, api, targetId, refresh, operation]);

  function selectTarget(id: string) {
    setSelectedTarget(targets.data?.find((item) => item.id === id) ?? null);
    setSelectedImage("");
    setResult(null);
    setChecking(true);
    setOperationError(null);
    setStopVmId(null);
  }

  async function perform(id: string, name: Operation, request: () => Promise<VmStatus | void>) {
    setOperation(name);
    setOperationError(null);
    try {
      const status = await request();
      if (status) setResult({ targetId: id, status: verifyTarget(status, id), error: null });
    } catch (error) {
      // A lost response may have followed a successful action. Wait for a fresh status.
      setResult(null);
      setOperationError({ title: OPERATION_ERRORS[name], error });
      targets.reload();
    } finally {
      setChecking(true);
      setOperation(null);
    }
  }

  if (!active) return null;
  if (!targets.data && targets.status === "loading") return <LoadingBlock>실행 대상을 불러오는 중…</LoadingBlock>;

  const current = result?.targetId === targetId ? result : null;
  const status = current?.status;
  const vmId = status?.state === "running" ? status.vm_id : null;
  const state = status?.state === "running" && !vmId ? "unknown" : status?.state ?? "unknown";
  const badge = STATE_BADGES[state];
  const images = status?.images ?? [];
  const image = images.includes(selectedImage) ? selectedImage : "";
  const available = !checking && operation === null;

  return (
    <section className="ss-vm-dock" aria-label="가상 머신 관리">
      {targets.error != null && (
        <InlineError title="실행 대상을 불러오지 못했습니다" error={targets.error} onRetry={targets.reload} />
      )}
      {targets.data?.length === 0 && (
        <p>사용할 수 있는 실행 대상이 없습니다. 로컬 Linux, WSL2 또는 SSH로 등록한 Linux 호스트가 필요합니다.</p>
      )}
      {targets.data && targets.data.length > 0 && (
        <div className="ss-vm-dock__fields">
          <Field label="VM 실행 대상">
            <select
              className="ss-select"
              value={targetId ?? ""}
              onChange={(event) => selectTarget(event.target.value)}
              disabled={operation !== null}
            >
              <option value="">실행 대상 선택</option>
              {targets.data.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </select>
          </Field>
          {targetId && (
            <Field label="게스트 이미지">
              <select
                className="ss-select"
                value={status?.image ?? image}
                onChange={(event) => setSelectedImage(event.target.value)}
                disabled={state !== "stopped" || operation !== null || !images.length}
              >
                <option value="">{images.length ? "이미지 선택" : "사용 가능한 이미지 없음"}</option>
                {status?.image && !images.includes(status.image) && <option>{status.image}</option>}
                {images.map((name) => <option key={name}>{name}</option>)}
              </select>
            </Field>
          )}
        </div>
      )}
      {targetId && (
        <>
          <div className="ss-vm-dock__row" role="status">
            {checking && !current && !operationError ? <span>VM 상태 확인 중…</span> : <Badge tone={badge.tone}>{badge.label}</Badge>}
            {status?.accelerator === "kvm" && <Badge>KVM</Badge>}
            {status?.accelerator === "tcg" && <Badge tone="warning">TCG</Badge>}
            {status?.message && <span>{status.message}</span>}
            {state === "unknown" && current && <span>상태를 다시 확인하면 VM을 관리할 수 있습니다.</span>}
          </div>
          {current?.error != null && <InlineError title="VM 상태를 조회하지 못했습니다" error={current.error} />}
          {operationError && <InlineError {...operationError} />}
          <div className="ss-vm-dock__row">
            <Button
              size="sm"
              variant="primary"
              busy={operation === "start"}
              disabled={!available || state !== "stopped" || !status?.qemu || !status.accelerator || !image}
              onClick={() => void perform(targetId, "start", () => api.startVm(target, image))}
            >
              VM 시작
            </Button>
            <Button
              size="sm"
              busy={operation === "console"}
              disabled={!available || !vmId}
              onClick={() => vmId && void perform(targetId, "console", () => onOpenConsole(targetId, vmId))}
            >
              시리얼 콘솔 열기
            </Button>
            <Button
              size="sm"
              variant="danger"
              busy={operation === "stop"}
              disabled={!available || !vmId}
              onClick={() => setStopVmId(vmId)}
            >
              VM 전원 끄기
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!available}
              onClick={() => {
                setChecking(true);
                setRefresh((count) => count + 1);
              }}
            >
              상태 새로고침
            </Button>
          </div>
          {state === "stopped" && (
            <p>
              실행 대상의 <code>~/.local/share/ssd-studio/vm/images/</code>에 x86-64 BIOS 부팅용{" "}
              <code>.raw</code> 또는 <code>.img</code> 파일을 두고 게스트의 시리얼 콘솔을 <code>ttyS0</code>로 설정하세요.
              게스트 디스크의 변경 사항은 VM을 끄면 사라집니다.
            </p>
          )}
          {vmId && <p>콘솔을 열었을 때 화면이 비어 있으면 Enter를 눌러 보세요.</p>}
          {stopVmId && (
            <ConfirmDialog
              title="가상 머신 전원 끄기"
              tone="danger"
              confirmLabel="전원 끄기"
              message={<p><strong>{target.label}</strong>의 VM 전원이 즉시 꺼지고 게스트 디스크의 변경 사항이 사라집니다.</p>}
              onClose={() => setStopVmId(null)}
              onConfirm={() => {
                if (operation || vmId !== stopVmId) {
                  throw new Error("실행 중인 VM을 확인할 수 없습니다. 상태를 확인한 뒤 다시 시도하세요.");
                }
                return perform(targetId, "stop", () => api.stopVm(targetId, stopVmId));
              }}
            />
          )}
        </>
      )}
    </section>
  );
}
