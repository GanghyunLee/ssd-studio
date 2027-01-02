import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { SsdProfile, VmMachine, VmStatus } from "../../api";
import { bootstrapFixture, jsonResponse, renderStudio } from "../../test/harness";
import { SsdProfilePanel } from "./SsdProfilePanel";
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

function setup(routes: Record<string, unknown>, view = <SsdProfilePanel />) {
  const { calls } = renderStudio(view, {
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

it("shows the disabled feature without reading profiles", async () => {
  const { calls } = renderStudio(<SsdProfilePanel />, { bootstrap: bootstrapFixture, routes: {} });
  expect(await screen.findByRole("heading", { name: "SSD 동결건조" })).toBeVisible();
  expect(screen.getByText("예정")).toBeVisible();
  expect(screen.queryByRole("button", { name: "규칙으로 만들기" })).not.toBeInTheDocument();
  expect(calls.some((call) => call.path === base)).toBe(false);
});

it("keeps keyboard focus inside the dialog while loading rules", async () => {
  const { user } = setup({ [`GET ${base}/${ref.id}`]: () => new Promise(() => {}) });
  await user.click(await button("규칙 보기"));
  const loading = screen.getByRole("dialog", { name: "SSD 프로파일 조회" });
  expect(within(loading).getByRole("button", { name: "닫기" })).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(await button("규칙 보기")).toHaveFocus();
});

it("shows the automatic storage location and opens the file picker only on request", async () => {
  const picker = vi.fn().mockRejectedValue(new DOMException("Cancelled", "AbortError"));
  vi.stubGlobal("showSaveFilePicker", picker);
  try {
    const path = "D:/Studio/ssd-profiles.sqlite3";
    const { user, calls } = setup({ [`GET ${base}`]: { profiles: [summary], storage_path: path } });
    expect(await screen.findByText(path)).toBeVisible();
    await user.click(await button("프로파일을 파일로 저장"));
    const save = await button("저장 위치 선택");
    expect(screen.getByText(/원본 일련번호와 보안 데이터/)).toBeVisible();
    expect(picker).not.toHaveBeenCalled();
    await user.click(save);
    expect(picker).toHaveBeenCalledOnce();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(save).toBeEnabled();
    expect(calls.every(call => call.method === "GET")).toBe(true);
  } finally {
    vi.unstubAllGlobals();
  }
});

it("opens a shared SSD file as a new profile only after confirmation", async () => {
  const { user, calls } = setup({ [`POST ${base}`]: { ...profile, id: "f".repeat(32) } });
  const contents = JSON.stringify({ format: "ssd-studio-profile", version: 1, ...profile });
  const file = new File([contents], "lab.ssd.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: async () => contents });
  await user.click(await button("프로파일 파일 열기"));
  await user.upload(screen.getByLabelText("SSD 프로파일 파일 (.ssd.json)"), file);
  expect(calls.every(call => call.method === "GET")).toBe(true);
  await user.click(await button("새 프로파일로 가져오기"));
  expect(await screen.findByRole("dialog", { name: "SSD 응답 규칙" })).toBeVisible();
  expect(calls.filter(call => call.method !== "GET")).toMatchObject([{
    method: "POST", path: base, body: { name: ref.name, serial: null, rules: profile.rules },
  }]);
  expect(calls.find(call => call.method === "POST")?.body).not.toHaveProperty("id");
});

it("browses saved rules, checks commands independently and protects edits and deletes with revisions", async () => {
  const { user, calls } = setup({
    [`POST ${base}/${ref.id}/replay`]: () => calls.filter((c) => c.method === "POST").length === 1
      ? { action: "respond", source: "captured", status: 0, data: "00010203" }
      : { action: "abort", source: null, status: 7, data: "" },
    [`PUT ${base}/${ref.id}`]: () => jsonResponse({ error: { code: "conflict", message: "버전 충돌" } }, 409),
    [`DELETE ${base}/${ref.id}`]: () => jsonResponse(undefined, 204),
  });
  expect(await screen.findByText(/장치 수집 1개/)).toBeVisible();
  await user.click(await button("규칙 보기"));
  expect(await screen.findByLabelText("저장된 응답 (hex)")).toHaveValue("00010203");
  await user.click(await button("재생 검사"));
  expect(await screen.findByText("규칙 응답 · 상태 0 · 장치 수집")).toBeVisible();
  expect(calls.find((c) => c.path.endsWith("/replay"))?.body).toEqual(command);
  expect(calls.find((c) => c.path.endsWith("/replay"))?.search).toBe("?revision=" + ref.revision);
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

it("overrides Identify SN without rewriting captured bytes and restores the original", async () => {
  const rule = { ...profile.rules[0]!, opcode: 6, nsid: 0, cdw: [1, 0, 0, 0, 0, 0], length: 4096,
    data: "00".repeat(4) + "414243" + "20".repeat(17) + "00".repeat(4072) };
  const saved = { ...ref, rules: [rule] };
  const { user, calls } = setup({
    [`GET ${base}/${ref.id}`]: saved,
    [`PUT ${base}/${ref.id}`]: { ...saved, serial: "LAB-7" },
  });
  await user.click(await button("규칙 보기"));
  expect(await screen.findByText("ABC")).toBeVisible();
  await user.click(await button("프로파일 편집"));
  const field = screen.getByLabelText("일련번호 (Serial Number)");
  expect(field).toHaveAttribute("placeholder", "ABC");
  for (const value of ["한글", " ", "X".repeat(21)]) {
    fireEvent.change(field, { target: { value } });
    expect(await button("저장")).toBeDisabled();
  }
  fireEvent.change(field, { target: { value: "LAB-7" } });
  await user.click(await button("저장"));
  expect(await screen.findByText("LAB-7")).toBeVisible();
  await user.click(await button("프로파일 편집"));
  await user.clear(screen.getByLabelText("일련번호 (Serial Number)"));
  await user.click(await button("저장"));
  const input = { name: saved.name, revision: saved.revision, rules: [rule] };
  expect(calls.filter((c) => c.method === "PUT").map((c) => c.body)).toEqual([{ ...input, serial: "LAB-7" }, input]);
});

it("resets Vendor state and blocks stale replay until the displayed revision is reloaded", async () => {
  const rule = { ...profile.rules[0]!, opcode: 194 };
  let revision = ref.revision;
  let attempt = 0;
  const { user, calls } = setup({
    [`GET ${base}/${ref.id}`]: () => ({ ...ref, revision, rules: [rule] }),
    [`POST ${base}/${ref.id}/replay`]: () => {
      if (++attempt === 2) {
        revision = "c".repeat(64);
        return jsonResponse({ error: { code: "conflict", message: "버전 충돌" } }, 409);
      }
      return { action: "respond", source: "defined", status: 0, next_state: 7, data: rule.data };
    },
  });
  await user.click(await button("규칙 보기"));
  await user.click(await button("재생 검사"));
  expect(await screen.findByText(/검사 상태 7/)).toBeVisible();
  await user.click(await button("재생 검사"));
  expect(await screen.findByRole("alert")).toHaveTextContent("검사 상태를 초기화");
  expect(screen.getByText(/검사 상태 0/)).toBeVisible();
  expect(JSON.parse(screen.getByLabelText<HTMLTextAreaElement>("검사할 명령 (JSON)").value).state).toBe(0);
  await user.click(await button("명령 복원"));
  expect(await button("재생 검사")).toBeDisabled();
  expect(await button("프로파일 편집")).toBeDisabled();
  await user.click(await button("프로파일 다시 조회"));
  expect(await screen.findByText(/버전 cccccccccccc/)).toBeVisible();
  await user.click(await button("재생 검사"));
  expect(calls.filter((c) => c.path.endsWith("/replay")).map((c) => c.search)).toEqual(
    [ref.revision, ref.revision, revision].map((id) => "?revision=" + id),
  );
});

it("creates a defined rule from JSON without reading a device", async () => {
  const rules = [{ ...command, status: 0, data: "01020304" }];
  let profiles: typeof summary[] = [];
  const { user, calls } = setup({
    [`GET ${base}`]: () => ({ profiles }),
    [`POST ${base}`]: () => {
      profiles = [{ ...summary, captured_count: 0 }];
      return { ...ref, rules: [{ ...rules[0], source: "defined" }] };
    },
  });
  await user.click(await button("규칙으로 만들기"));
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  const input = screen.getByLabelText("응답 규칙 (JSON 배열)");
  fireEvent.change(input, { target: { value: "[bad" } });
  await user.click(await button("저장"));
  expect(await screen.findByRole("alert")).toHaveTextContent("JSON 형식");
  fireEvent.change(input, { target: { value: JSON.stringify(rules) } });
  await user.click(await button("저장"));
  expect(await screen.findByText("직접 정의")).toBeVisible();
  await user.click(await button("목록으로"));
  expect(await screen.findByText(ref.name)).toBeVisible();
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
  await user.click(await button("규칙으로 만들기"));
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  await user.click(await button("외부 명령 기록 추가"));
  expect(screen.getByText(/외부 기록은 직접 정의/)).toBeVisible();
  await user.click(await button("Security Send 예시 넣기"));
  await user.click(await button("규칙으로 변환해 추가"));
  expect(await screen.findByText(/병합 후 규칙 1개/)).toBeVisible();
  expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ latest: true, base: [], entries: [{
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

it("requires fresh consent for incomplete recordings after each input or file replacement", async () => {
  const { user, calls } = setup({ [`POST ${base}/trace`]: { rules: profile.rules, preserved: 0 } });
  await user.click(await button("규칙으로 만들기"));
  await user.click(await button("외부 명령 기록 추가"));
  const submit = await button("규칙으로 변환해 추가");
  const input = screen.getByLabelText("외부 명령 기록 (JSON 배열)");
  const entries = [{ sqe: "00".repeat(64), cqe: "00".repeat(16), buffer: "" }];
  const source = JSON.stringify({ dropped: 0, missed: 2, entries, accept_incomplete: true });
  fireEvent.change(input, { target: { value: source } });
  expect(await screen.findByRole("alert")).toHaveTextContent(/dropped\) 0건.*missed\) 2건/);
  expect(submit).toBeDisabled();
  const consent = () => screen.getByRole("checkbox", { name: /누락된 명령/ });
  await user.click(consent());
  expect(submit).toBeEnabled();
  fireEvent.change(input, { target: { value: source + " " } });
  expect(consent()).not.toBeChecked();
  await user.click(consent());
  const upload = screen.getByLabelText("수집 파일 (JSON 또는 JSONL)");
  fireEvent.change(upload, { target: { files: [{ size: source.length, text: async () => source }] } });
  await screen.findByRole("alert");
  expect(consent()).not.toBeChecked();
  expect(submit).toBeDisabled();
  expect(calls.some((c) => c.method === "POST")).toBe(false);
  await user.click(consent());
  await user.click(submit);
  expect(await screen.findByText(/누락이 있는 기록/)).toBeVisible();
  expect(calls.find((c) => c.method === "POST")?.body).toEqual({
    latest: true, base: [], entries, dropped: 0, missed: 2, accept_incomplete: true,
  });
});

it("keeps the draft unchanged and skips conversion for observation-only traces", async () => {
  const { user, calls } = setup({});
  await user.click(await button("규칙 보기"));
  await user.click(await button("프로파일 편집"));
  const label = "응답 규칙 (JSON 배열)";
  const draft = screen.getByLabelText<HTMLTextAreaElement>(label).value;
  await user.click(await button("외부 명령 기록 추가"));
  const observations = [{ ...command, count: 1, status: 0, result: 0 }];
  fireEvent.change(screen.getByLabelText("외부 명령 기록 (JSON 배열)"), {
    target: { value: JSON.stringify({ entries: [], observations }) },
  });
  await user.click(await button("규칙으로 변환해 추가"));
  expect(await screen.findByText(/관찰 전용 명령 1종/)).toBeVisible();
  expect(screen.getByLabelText(label)).toHaveValue(draft);
  expect(calls.some((call) => call.method === "POST")).toBe(false);
});

it("rejects malformed loss counters before sending any trace entries", async () => {
  const { user, calls } = setup({});
  await user.click(await button("규칙으로 만들기"));
  await user.click(await button("외부 명령 기록 추가"));
  const input = screen.getByLabelText("외부 명령 기록 (JSON 배열)");
  for (const dropped of [-1, "2", true, 0.5, null]) {
    fireEvent.change(input, { target: { value: JSON.stringify({ dropped, entries: [{ buffer: "" }] }) } });
    await user.click(await button("규칙으로 변환해 추가"));
    expect(await screen.findByRole("alert")).toHaveTextContent("0 이상의 정수");
  }
  expect(calls.some((c) => c.method === "POST")).toBe(false);
});

it("keeps the current draft after a trace rejection and appends a successful retry", async () => {
  let failed = true;
  const rule = { ...command, offset: 8, data: "01020304", status: 0, source: "defined" };
  const { user, calls } = setup({
    [`POST ${base}/trace`]: () => failed
      ? jsonResponse({ error: { code: "invalid_request", message: "CID 불일치" } }, 422) : { rules: [...original, rule] },
  });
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
  expect(calls.find((c) => c.method === "POST")?.body).toMatchObject({ latest: true, base: original });
  expect(calls.some((c) => c.method === "PUT")).toBe(false);
});

it("captures only after explicit local device confirmation and clears selection when refreshed", async () => {
  const device = { id: "c".repeat(64), path: "/dev/nvme0", model: "NVMe", serial: "SN1" };
  let finish!: (result: SsdProfile) => void;
  const capture = new Promise<SsdProfile>((resolve) => { finish = resolve; });
  const { user, calls } = setup({
    [`GET ${base}/devices`]: { devices: [device], message: null },
    [`POST ${base}/capture`]: () => capture,
  });
  expect(await screen.findByText(/실제 SSD의 NVMe 응답을 캡처해 가상 SSD/)).toBeVisible();
  await user.click(await button("로컬 응답 캡처"));
  expect(screen.getByText(/RAE=0과 RAE=1/)).toBeVisible();
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  const submit = await button("캡처 시작");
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
  expect(await button("캡처 중…")).toBeDisabled();
  finish(profile);
  expect(await screen.findByText(/캡처 완료 · 응답 규칙 1개/)).toBeVisible();
  expect(screen.getByRole("radio", { name: /SMART\/Health.*위치 0바이트 · 길이 4바이트 · 상태 0/ })).toBeChecked();
  expect(await screen.findByText("장치 수집")).toBeVisible();
  expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{
    name: ref.name, device_id: device.id, confirmed: true,
  }]);
});

it("binds a remote read to the selected POSIX SSH host and connection version", async () => {
  const device = { id: "c".repeat(64), path: "/dev/nvme0", model: "NVMe", serial: "SN1" };
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/devices`]: { devices: [device], message: null },
    [`POST ${base}/capture`]: profile,
  });
  await user.click(await button("SSH 응답 캡처"));
  await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  await user.selectOptions(await screen.findByLabelText("SSH NVMe 장치"), device.id);
  expect(calls.find((c) => c.path.endsWith("/devices"))?.search)
    .toBe("?environment_id=ssh%3Alab&connection_version=v1");
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  await user.click(screen.getByRole("checkbox"));
  await user.click(await button("캡처 시작"));
  expect(calls.find((c) => c.method === "POST")?.body).toEqual({
    name: ref.name, device_id: device.id, confirmed: true, environment_id: target.id, connection_version: "v1",
  });
});

it.each(["로컬", "SSH"])("adds a confirmed %s capture to an existing profile by ID and revision", async (location) => {
  const device = { id: "c".repeat(64), path: "/dev/nvme0", model: "NVMe", serial: "SN1" };
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/devices`]: { devices: [device], message: null },
    [`POST ${base}/${ref.id}/capture`]: { ...profile, revision: "d".repeat(64) },
  });
  const add = await button("녹화 추가");
  expect(add).toHaveAttribute("title", "녹화 추가");
  await user.click(add);
  const chooser = within(await screen.findByRole("dialog", { name: "녹화 추가" }));
  await user.click(chooser.getByRole("button", { name: location + " 응답 캡처" }));
  if (location === "SSH") await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  await user.selectOptions(await screen.findByLabelText(location + " NVMe 장치"), device.id);
  expect(screen.queryByLabelText("프로파일 이름")).toBeNull();
  expect(await button("캡처 시작")).toBeDisabled();
  await user.click(screen.getByRole("checkbox", { name: /같은 명령의 응답을 교체/ }));
  await user.click(await button("캡처 시작"));
  expect(await screen.findByText(/버전 d{12}/)).toBeVisible();
  const posts = calls.filter(c => c.method === "POST");
  expect(posts).toHaveLength(1);
  expect(posts[0]?.path).toBe(`${base}/${ref.id}/capture`);
  expect(posts[0]?.body).toEqual({
    revision: ref.revision, device_id: device.id, confirmed: true,
    ...(location === "SSH" ? { environment_id: target.id, connection_version: "v1" } : {}),
  });
});

it.each([409, 404])("requires a fresh target after an append capture fails with %i", async (status) => {
  const device = { id: "c".repeat(64), path: "/dev/nvme0", model: "NVMe", serial: "SN1" };
  let latest = profile;
  const { user, calls } = setup({
    [`GET ${base}/${ref.id}`]: () => latest,
    [`GET ${base}/devices`]: { devices: [device], message: null },
    [`POST ${base}/${ref.id}/capture`]: () => jsonResponse({
      error: { code: status === 404 ? "not_found" : "profile_revision_conflict", message: "변경됨" },
    }, status),
  });
  async function chooseLocal() {
    const chooser = within(await screen.findByRole("dialog", { name: "녹화 추가" }));
    await user.click(chooser.getByRole("button", { name: "로컬 응답 캡처" }));
    await user.selectOptions(await screen.findByLabelText("로컬 NVMe 장치"), device.id);
  }
  await user.click(await button("녹화 추가"));
  await chooseLocal();
  await user.click(screen.getByRole("checkbox"));
  latest = { ...profile, revision: "e".repeat(64), name: "수정된 SSD" };
  await user.click(await button("캡처 시작"));
  if (status === 404) {
    await user.click(await button("목록으로"));
    expect(screen.queryByRole("dialog")).toBeNull();
    return;
  }
  await user.click(await button("프로파일 다시 조회"));
  expect(await screen.findByText("수정된 SSD")).toBeVisible();
  await chooseLocal();
  expect(await button("캡처 시작")).toBeDisabled();
  expect(calls.filter(c => c.method === "POST")).toHaveLength(1);
});

it.each([200, 409, 404])("retains an SSH recording until explicit save (update status %i)", async (status) => {
  const added = { ...profile.rules[0]!, offset: 4, source: "defined" };
  const rules = [...profile.rules, added];
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/${ref.id}`]: { ...profile, serial: "SN1" },
    [`GET ${base}/collector`]: { session_id: "a".repeat(32), stopped: true, bdf: "0000:01:00.0", include_vendor: false },
    [`POST ${base}/collector`]: { rules, captured: 1, reads: 2, writes: 0, other_io: 0, skipped: 0, preserved: 0, observations: [] },
    [`PUT ${base}/${ref.id}`]: () => status !== 200
      ? jsonResponse({ error: { code: status === 404 ? "not_found" : "profile_revision_conflict", message: "변경됨" } }, status)
      : { ...profile, serial: "SN1", rules },
    [`POST ${base}`]: { ...profile, id: "d".repeat(32), serial: "SN1", rules },
  });
  await user.click(await button("녹화 추가"));
  const chooser = within(await screen.findByRole("dialog", { name: "녹화 추가" }));
  await user.click(chooser.getByRole("button", { name: "명령 녹화 세션" }));
  await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  await user.click(await screen.findByRole("checkbox", { name: /종료된 기록/ }));
  await user.click(await button("기록 가져오기"));
  expect(await screen.findByText(/병합 후 규칙 2개/)).toBeVisible();
  expect(calls.find(c => c.method === "POST")?.body).toMatchObject({ base: profile.rules });
  expect(calls.some(c => c.method === "PUT")).toBe(false);
  await user.click(await button("저장"));
  expect(calls.find(c => c.method === "PUT")).toMatchObject({
    path: `${base}/${ref.id}`, body: { name: ref.name, revision: ref.revision, serial: "SN1", rules },
  });
  if (status !== 200) {
    if (status === 409) expect(await button("초안 버리고 다시 조회")).toBeEnabled();
    else {
      expect(await screen.findByText(/원본이 삭제되었습니다/)).toBeVisible();
      expect(screen.queryByRole("button", { name: "초안 버리고 다시 조회" })).toBeNull();
    }
    await user.click(await button("새 프로파일로 저장"));
    expect(calls.find(c => c.method === "POST" && c.path === base)?.body).toEqual({ name: ref.name, serial: "SN1", rules });
    expect(calls.filter(c => c.method === "PUT")).toHaveLength(1);
  }
});

it("imports an entire SSH vendor session without per-command prompts and keeps observations separate", async () => {
  const session = { session_id: "a".repeat(32), stopped: false, bdf: "0000:01:00.0", include_vendor: true };
  const rules = Array.from({ length: 160 }, (_, i) => ({
    ...command, opcode: 194, cdw: [i, 0, 0, 0, 0, 0], data: "00010203", status: 0,
  }));
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/collector`]: { ...session, oversize_count: 0, max_payload_bytes: 1048576 },
    [`POST ${base}/collector`]: { rules, captured: 160, reads: 3, writes: 1, skipped: 0, other_io: 0,
      preserved: 0, observations: [{ opcode: 128, nsid: 1, cdw: [4, 0, 0, 0, 0, 0], result: 0, status: 0, count: 1 }] },
    [`POST ${base}`]: { ...ref, rules },
  });
  await user.click(await button("명령 녹화 세션"));
  expect(screen.getByText(/PCIe 원본 패킷은 수집하지 않습니다/)).toBeVisible();
  await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  expect(await screen.findByText("녹화 중")).toBeVisible();
  expect(await screen.findByText(/Vendor 및 Telemetry 포함/)).toHaveTextContent("Vendor Send 입력 원문");
  expect(await screen.findByText(/최대 요청 크기 1048576바이트/)).toBeVisible();
  const submit = await button("녹화 정지 및 가져오기");
  expect(submit).toBeDisabled();
  await user.click(screen.getByRole("checkbox", { name: /이 호스트의 수집을 종료/ }));
  await user.click(submit);
  expect(await screen.findByText(/Format NVM/)).toBeVisible();
  await user.type(screen.getByLabelText("프로파일 이름"), ref.name);
  expect(calls.find((c) => c.method === "POST")?.body).toEqual({
    ...session, base: [], confirmed: true, environment_id: target.id, connection_version: "v1",
  });
  await user.click(await button("저장"));
  expect(calls.find((c) => c.method === "POST" && c.path === base)?.body).toEqual({ name: ref.name, rules });
});

it("requires a fresh session check and confirmation after a failed recording stop", async () => {
  let stopped = false;
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/collector`]: () => ({
      bdf: "0000:01:00.0", session_id: "a".repeat(32), stopped, include_vendor: false,
    }),
    [`POST ${base}/collector`]: () => jsonResponse({ error: { code: "unavailable", message: "SSH 오류" } }, 503),
  });
  await user.click(await button("명령 녹화 세션"));
  await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  await user.click(await screen.findByRole("checkbox", { name: /이 호스트의 수집을 종료/ }));
  await user.click(await button("녹화 정지 및 가져오기"));
  expect(await screen.findByText("상태 확인 필요")).toBeVisible();
  expect(screen.getByRole("checkbox")).toBeDisabled();
  stopped = true;
  await user.click(await button("세션 새로고침"));
  expect(await screen.findByText("녹화 종료")).toBeVisible();
  expect(await button("기록 가져오기")).toBeDisabled();
  await user.click(screen.getByRole("checkbox", { name: /종료된 기록/ }));
  expect(await button("기록 가져오기")).toBeEnabled();
  expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
});

it("warns about an incomplete collector session before requesting the snapshot", async () => {
  const { user, calls } = setup({
    "GET /api/studio/environments": [
      { id: target.id, kind: "ssh", available: true, connection_version: "v1", label: "Lab" },
    ],
    "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
    [`GET ${base}/collector`]: {
      bdf: "0000:01:00.0", session_id: "a".repeat(32), stopped: true, include_vendor: true,
      oversize_count: 3, max_payload_bytes: 1048577,
    },
  });
  await user.click(await button("규칙으로 만들기"));
  await user.click(await button("SSH 수집 기록 가져오기"));
  await user.selectOptions(await screen.findByLabelText("수집 호스트"), "ssh:lab/v1");
  expect(await screen.findByRole("alert")).toHaveTextContent(/불완전.*3건/);
  expect(screen.getByRole("alert")).toHaveTextContent("--allow-incomplete");
  expect(screen.getByRole("checkbox", { name: /종료된 기록/ })).toBeDisabled();
  expect(screen.getByText("녹화 종료")).toBeVisible();
  expect(await button("기록 가져오기")).toBeDisabled();
  expect(screen.getByText(/최대 요청 크기 1048577바이트/)).toBeVisible();
  expect(calls.some((c) => c.method === "POST")).toBe(false);
});

it("pages a 16,384-rule profile and large hex fields while replaying the entire input", async () => {
  const payload = "cc".repeat(1024 ** 2);
  const rules = Array.from({ length: 16384 }, (_, i) => ({ ...profile.rules[0]!, offset: i * 4 }));
  rules[0] = { ...rules[0]!, length: 1024 ** 2, data: "aa".repeat(4096) + "bb".repeat(1024 ** 2 - 4096) };
  rules[16383] = { ...rules[0], opcode: 193, payload, data: "" };
  const { user, calls } = setup({
    [`GET ${base}/${ref.id}`]: { ...ref, rules },
    [`POST ${base}/${ref.id}/replay`]: { action: "respond", source: "defined", status: 0, data: "" },
  });
  await user.click(await button("규칙 보기"));
  const list = await screen.findByRole("radiogroup", { name: "저장된 규칙" });
  expect(within(list).getAllByRole("radio")).toHaveLength(32);
  expect(screen.getByLabelText("저장된 응답 (hex)")).toHaveValue("aa".repeat(4096));
  await user.click(await button("다음 저장된 응답 (hex) 바이트"));
  expect(screen.getByLabelText("저장된 응답 (hex)")).toHaveValue("bb".repeat(4096));
  const page = screen.getByLabelText("규칙 페이지");
  fireEvent.change(page, { target: { value: "512" } });
  fireEvent.blur(page);
  await user.click(screen.getByRole("radio", { name: /16384.*Vendor 0xc1/ }));
  expect(screen.getByLabelText("저장된 입력 (hex)")).toHaveValue("cc".repeat(4096));
  expect(screen.getByLabelText<HTMLTextAreaElement>("검사할 명령 (JSON)").value.length).toBeLessThan(500);
  await user.click(await button("재생 검사"));
  expect(calls.find((c) => c.path.endsWith("/replay"))?.body).toMatchObject({ payload });
  await user.click(await button("프로파일 편집"));
  expect(screen.queryByLabelText("응답 규칙 (JSON 배열)")).toBeNull();
  expect(screen.getByText(/전체 JSON 편집 · 16384개/)).toBeVisible();
});

it("allows a 72 MiB trace file containing 16,384 records and rejects larger files before reading", async () => {
  const { user, calls } = setup({
    [`POST ${base}/trace`]: { rules: profile.rules, preserved: 0 },
  });
  await user.click(await button("규칙으로 만들기"));
  await user.click(await button("외부 명령 기록 추가"));
  const input = screen.getByLabelText("수집 파일 (JSON 또는 JSONL)");
  const line = { sqe: "00".repeat(64), cqe: "00".repeat(16), buffer: "" };
  const text = vi.fn(async () => JSON.stringify(Array(16384).fill(line)));
  const limit = 72 * 1024 ** 2;
  fireEvent.change(input, { target: { files: [{ size: limit + 1, text }] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("72 MiB");
  expect(text).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { files: [{ size: limit, text }] } });
  await screen.findByText(/MiB를 불러왔습니다/);
  await user.click(await button("규칙으로 변환해 추가"));
  expect(await screen.findByText(/병합 후 규칙/)).toBeVisible();
  expect((calls.find((c) => c.method === "POST")?.body as { entries: unknown[] }).entries).toHaveLength(16384);
});

function setupVm(routes: Record<string, unknown>) {
  return setup(routes, <VmDock active onOpenConsole={vi.fn()} />);
}

it("starts a VM with a confirmed revision and displays the running snapshot", async () => {
  let status = { ...stopped, freeze_dry: true };
  const { user, calls } = setupVm({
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
  const { user, calls } = setupVm({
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
  const { user } = setupVm({
    "GET /api/studio/vms/targets": [{ ...target, platform }],
    "GET /api/studio/vms/status": { ...stopped, freeze_dry: supported, machines: [{ ...machine, guest }] },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), target.id);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("button", { name: /SSD 프로파일 연결 후 시작/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "SSD 동결건조" })).not.toBeInTheDocument();
});
