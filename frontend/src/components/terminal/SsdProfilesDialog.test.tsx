import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { SsdProfile, VmMachine, VmStatus } from "../../api";
import { bootstrapFixture, jsonResponse, renderStudio } from "../../test/harness";
import { VmDock } from "./VmDock";

const bootstrap = { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true, freeze_dry: true } };
const base = "/api/studio/ssd-profiles";
const command = { opcode: 2, nsid: 4294967295, cdw: [2, 0, 0, 0, 0, 0] as const, offset: 0, length: 4, payload: "" };
const ref = { id: "a".repeat(32), name: "실험 SSD", revision: "b".repeat(64) };
const summary = { ...ref, rule_count: 1, captured_count: 1 };
const profile: SsdProfile = {
  ...ref, rules: [{ ...command, cdw: [...command.cdw], status: 0, data: "00010203", source: "captured" }],
};
const target = { id: "ssh:lab", label: "실험실 Linux", platform: "linux", target_version: "original" };
const machine: VmMachine = {
  machine_id: "m1", name: "실험 VM", iso: null, boot: "disk", memory_mb: 4096, cpus: 2, disk_gb: 32,
  guest: "linux", force_tcg: false,
};
const stopped: VmStatus = {
  environment_id: target.id, state: "stopped", vm_id: null, machine_id: null, image: null, iso: null,
  images: [], machines: [machine], isos: [], qemu: true, qemu_version: "QEMU 10", qemu_img: true,
  kvm: true, whpx: false, tcg: true, graphics: true, free_bytes: 32 * 2 ** 30, accelerator: "kvm", message: "",
};

function setup(routes: Record<string, unknown>) {
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    bootstrap, routes: {
      "GET /api/studio/vms/targets": [target],
      [`GET ${base}`]: { profiles: [summary] },
      [`GET ${base}/${ref.id}`]: profile,
      ...routes,
    },
  });
  return { user: userEvent.setup(), calls };
}

function button(name: string) {
  return screen.findByRole("button", { name });
}

it("keeps keyboard focus inside the dialog while loading rules", async () => {
  const { user } = setup({ [`GET ${base}/${ref.id}`]: () => new Promise(() => {}) });
  await user.click(await button("SSD 프로파일 관리"));
  await user.click(await button("규칙 보기"));
  const loading = screen.getByRole("dialog", { name: "SSD 프로파일 조회" });
  expect(within(loading).getByRole("button", { name: "닫기" })).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(await button("규칙으로 만들기")).toBeVisible();
});

it("browses saved rules, checks commands independently and protects edits and deletes with revisions", async () => {
  const { user, calls } = setup({
    [`POST ${base}/${ref.id}/replay`]: () => calls.filter((c) => c.method === "POST").length === 1
      ? { action: "respond", source: "captured", status: 0, data: "00010203" }
      : { action: "abort", source: null, status: 7, data: "" },
    [`PUT ${base}/${ref.id}`]: () => jsonResponse({ error: { code: "conflict", message: "버전 충돌" } }, 409),
    [`DELETE ${base}/${ref.id}`]: () => jsonResponse(undefined, 204),
  });
  await user.click(await button("SSD 프로파일 관리"));
  expect(await screen.findByText(/장치 수집 1개/)).toBeVisible();
  await user.click(await button("규칙 보기"));
  expect(await screen.findByLabelText("저장된 응답 (hex)")).toHaveValue("00010203");
  await user.click(await button("재생 검사"));
  expect(await screen.findByText("규칙 응답 · 상태 0 · 장치 수집")).toBeVisible();
  expect(calls.find((c) => c.path.endsWith("/replay"))?.body).toEqual(command);
  fireEvent.change(screen.getByLabelText("검사할 명령 (JSON)"), { target: { value: JSON.stringify({ ...command, offset: 4 }) } });
  expect(screen.queryByText(/규칙 응답/)).not.toBeInTheDocument();
  await user.click(await button("재생 검사"));
  expect(await screen.findByText("명령 중단 (Abort) · 상태 7")).toBeVisible();
  await user.click(await button("프로파일 편집"));
  await user.type(screen.getByLabelText("프로파일 이름"), " 2");
  await user.click(await button("저장"));
  expect(await screen.findByRole("alert")).toHaveTextContent("버전 충돌");
  expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
    revision: ref.revision, name: "실험 SSD 2", rules: profile.rules,
  });
  await user.click(await button("취소"));
  await user.click(await button("목록으로"));
  await user.click(await button("삭제"));
  expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  await user.click(await button("프로파일 삭제"));
  expect(calls.find((c) => c.method === "DELETE")?.search).toEqual(`?revision=${ref.revision}`);
  expect(calls.some((c) => c.path.endsWith("/devices"))).toBe(false);
});

it("creates a defined rule from JSON without reading a device", async () => {
  const rules = [{ ...command, status: 0, data: "01020304" }];
  const { user, calls } = setup({
    [`GET ${base}`]: { profiles: [] },
    [`POST ${base}`]: { ...ref, rules: [{ ...rules[0], source: "defined" }] },
  });
  await user.click(await button("SSD 프로파일 관리"));
  await user.click(await button("규칙으로 만들기"));
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  const input = screen.getByLabelText("응답 규칙 (JSON 배열)");
  fireEvent.change(input, { target: { value: "[bad" } });
  await user.click(await button("저장"));
  expect(await screen.findByRole("alert")).toHaveTextContent("JSON 형식");
  fireEvent.change(input, { target: { value: JSON.stringify(rules) } });
  await user.click(await button("저장"));
  expect(await screen.findByText("직접 정의")).toBeVisible();
  expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ name: ref.name, rules }]);
  expect(calls.some((c) => c.path.endsWith("/devices"))).toBe(false);
});

it("converts a Security Send trace into editable rules without automatically saving", async () => {
  const send = { ...command, opcode: 129, nsid: 0, cdw: [0, 0, 0, 0, 0, 0], length: 2, payload: "1122",
    status: 0, data: "", source: "defined" };
  const { user, calls } = setup({
    [`POST ${base}/trace`]: { rules: [send] },
    [`POST ${base}`]: { ...ref, rules: [send] },
  });
  await user.click(await button("SSD 프로파일 관리"));
  await user.click(await button("규칙으로 만들기"));
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  await user.click(await button("외부 명령 기록 추가"));
  expect(screen.getByText(/외부 기록은 직접 정의/)).toBeVisible();
  await user.click(await button("Security Send 예시 넣기"));
  await user.click(await button("규칙으로 변환해 추가"));
  expect(await screen.findByText(/규칙 1개를 추가/)).toBeVisible();
  expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ entries: [{
    sqe: "81000100" + "00".repeat(40) + "02000000" + "00".repeat(16),
    cqe: "00".repeat(12) + "01000100", buffer: "1122",
  }] }]);
  const input = screen.getByLabelText<HTMLTextAreaElement>("응답 규칙 (JSON 배열)");
  expect(JSON.parse(input.value)).toEqual([send]);
  const edited = { ...send, status: 7 };
  fireEvent.change(input, { target: { value: JSON.stringify([edited]) } });
  await user.click(await button("저장"));
  expect(calls.find((c) => c.method === "POST" && c.path === base)?.body).toEqual({ name: ref.name, rules: [edited] });
});

it("keeps the current draft after a trace rejection and appends a successful retry", async () => {
  let failed = true;
  const rule = { ...command, offset: 8, data: "01020304", status: 0, source: "defined" };
  const { user, calls } = setup({
    [`POST ${base}/trace`]: () => failed
      ? jsonResponse({ error: { code: "invalid_request", message: "CID 불일치" } }, 422) : { rules: [rule] },
  });
  await user.click(await button("SSD 프로파일 관리"));
  await user.click(await button("규칙 보기"));
  await user.click(await button("프로파일 편집"));
  const original = [{ ...profile.rules[0], offset: 4 }];
  fireEvent.change(screen.getByLabelText("응답 규칙 (JSON 배열)"), { target: { value: JSON.stringify(original) } });
  await user.click(await button("외부 명령 기록 추가"));
  await user.click(await button("Security Send 예시 넣기"));
  await user.click(await button("규칙으로 변환해 추가"));
  expect(await screen.findByRole("alert")).toHaveTextContent("CID 불일치");
  failed = false;
  await user.click(await button("규칙으로 변환해 추가"));
  const input = await screen.findByLabelText<HTMLTextAreaElement>("응답 규칙 (JSON 배열)");
  expect(JSON.parse(input.value)).toEqual([...original, rule]);
  expect(calls.some((c) => c.method === "PUT")).toBe(false);
});

it("captures only after explicit local device confirmation and clears selection when refreshed", async () => {
  const device = { id: "c".repeat(64), path: "/dev/nvme0", model: "NVMe", serial: "SN1" };
  const { user, calls } = setup({
    [`GET ${base}/devices`]: { devices: [device], message: null },
    [`POST ${base}/capture`]: profile,
  });
  await user.click(await button("SSD 프로파일 관리"));
  await user.click(await button("로컬 NVMe 수집"));
  expect(screen.getByText(/RAE=0과 RAE=1/)).toBeVisible();
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  const submit = await button("수집하고 저장");
  await user.selectOptions(await screen.findByLabelText("로컬 NVMe 장치"), device.id);
  expect(submit).toBeDisabled();
  await user.click(screen.getByRole("checkbox"));
  expect(submit).toBeEnabled();
  await user.click(await button("장치 새로고침"));
  expect(await screen.findByLabelText("로컬 NVMe 장치")).toHaveValue("");
  expect(submit).toBeDisabled();
  await user.selectOptions(screen.getByLabelText("로컬 NVMe 장치"), device.id);
  await user.click(screen.getByRole("checkbox"));
  await user.click(submit);
  expect(await screen.findByText("장치 수집")).toBeVisible();
  expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{
    name: ref.name, device_id: device.id, confirmed: true,
  }]);
});

it("starts a VM with a confirmed revision and displays the running snapshot", async () => {
  let status = { ...stopped, freeze_dry: true };
  const { user, calls } = setup({
    "GET /api/studio/vms/status": () => status,
    "POST /api/studio/vms/machines/start": () => (status = {
      ...status, state: "running", instances: [{
        vm_id: "run", state: "running", machine_id: machine.machine_id, image: null, iso: null, accelerator: "kvm",
        graphics: true, serial: true, message: "", ssd_profile: ref,
      }],
    }),
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), target.id);
  await user.click(await button("실험 VM SSD 프로파일 연결 후 시작"));
  const dialog = within(screen.getByRole("dialog"));
  const start = dialog.getByRole("button", { name: "연결하고 시작" });
  await user.selectOptions(await dialog.findByLabelText("SSD 프로파일"), ref.id);
  expect(start).toBeDisabled();
  await user.click(dialog.getByRole("checkbox", { name: /실행 호스트와 게스트/ }));
  await user.click(start);
  expect(await screen.findByText(/쓰기 미보존/)).toHaveTextContent(ref.name);
  expect(calls.find((c) => c.path.endsWith("/machines/start"))?.body).toEqual({
    environment_id: target.id, target_version: target.target_version, machine_id: machine.machine_id,
    ssd_profile_id: ref.id, ssd_profile_revision: ref.revision, confirmed: true,
  });
});

it("requires reselection after a profile changes and keeps a regular start separate", async () => {
  const { user, calls } = setup({
    "GET /api/studio/vms/status": { ...stopped, freeze_dry: true },
    "POST /api/studio/vms/machines/start": () => jsonResponse({ error: { code: "conflict", message: "버전 충돌" } }, 409),
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), target.id);
  await user.click(await button("실험 VM SSD 프로파일 연결 후 시작"));
  const dialog = within(screen.getByRole("dialog"));
  await user.selectOptions(await dialog.findByLabelText("SSD 프로파일"), ref.id);
  await user.click(dialog.getByRole("checkbox"));
  const start = dialog.getByRole("button", { name: "연결하고 시작" });
  await user.click(start);
  expect(await dialog.findByRole("alert")).toHaveTextContent("버전 충돌");
  expect(dialog.getByRole("checkbox")).not.toBeChecked();
  expect(start).toBeDisabled();
  await user.click(dialog.getByRole("button", { name: "목록 새로고침" }));
  expect(await dialog.findByLabelText("SSD 프로파일")).toHaveValue("");
  await user.click(dialog.getByRole("button", { name: "취소" }));
  await user.click(await button("실험 VM 시작"));
  expect(calls.filter((c) => c.path.endsWith("/machines/start")).at(-1)?.body).toEqual({
    environment_id: target.id, target_version: target.target_version, machine_id: machine.machine_id,
  });
});

it.each([
  ["windows", true, "linux", /Windows 호스트는 SSD 프로파일/],
  ["linux", false, "linux", /이 호스트에 동결건조 확장/],
  ["linux", true, "windows-11", /Windows 11 VM은 SSD 프로파일/],
] as const)("hides attachment on %s with extension %s for %s", async (platform, supported, guest, message) => {
  const { user } = setup({
    "GET /api/studio/vms/targets": [{ ...target, platform }],
    "GET /api/studio/vms/status": { ...stopped, freeze_dry: supported, machines: [{ ...machine, guest }] },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), target.id);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("button", { name: /SSD 프로파일 연결 후 시작/ })).not.toBeInTheDocument();
  expect(await button("SSD 프로파일 관리")).toBeEnabled();
});
