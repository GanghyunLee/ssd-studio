import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { SsdRule } from "../../api";
import { SsdVendorEditor, vendorTransition } from "./SsdVendorEditor";

function rule(index: number, overrides: Partial<SsdRule> = {}): SsdRule {
  return {
    opcode: 0xc2, nsid: 3, cdw: [index, 0, 0, 0, 0, 0xff], offset: 0, length: 4,
    payload: "", data: "d00dcafe", status: 0, result: 4, source: "captured", ...overrides,
  };
}

async function open(rules: SsdRule[]) {
  const onChange = vi.fn<(next: SsdRule[]) => void>();
  const view = render(<SsdVendorEditor rules={rules} onChange={onChange} />);
  fireEvent.click(screen.getByText("Vendor 명령 동작 설명"));
  const search = await screen.findByLabelText("Vendor 규칙 검색");
  return { onChange, search, ...view };
}

const apply = () => screen.getByRole("button", { name: "설명을 규칙 초안에 반영" });
const prompt = (value: string) => fireEvent.change(screen.getByLabelText("동작 설명"), { target: { value } });

it("accepts only deterministic Korean state descriptions", () => {
  expect(vendorTransition("항상 응답")).toEqual({ state: null, next_state: null });
  expect(vendorTransition(" 상태 0에서 65535로 변경 ")).toEqual({ state: 0, next_state: 65535 });
  for (const invalid of ["상태 65536에서 응답", "항상 70000으로 변경", "항상 응답 후 실행", ""]) {
    expect(vendorTransition(invalid)).toBeNull();
  }
});

it("limits rendered options and finds rules by opcode, namespace and command words", async () => {
  const { onChange, search, container } = await open(Array.from({ length: 4096 }, (_, i) => rule(i)));
  expect(screen.getAllByRole("option")).toHaveLength(8);
  expect(container.textContent).not.toContain("d00dcafe");
  fireEvent.click(screen.getByText("다음 보기"));
  expect(screen.getByRole("combobox")).toHaveValue("8");
  fireEvent.change(search, { target: { value: "opcode=0xC2 NSID=3 cdw10=4095 cdw15=0xff" } });
  expect(screen.getByRole("combobox")).toHaveValue("4095");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  fireEvent.change(search, { target: { value: "opcode=0xc4" } });
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(onChange).not.toHaveBeenCalled();
});

it("applies once to an explicit filtered opcode group across pages and keeps all response data", async () => {
  const group = Array.from({ length: 12 }, (_, i) => rule(i));
  const other = [rule(12, { nsid: 2 }), rule(13, { opcode: 0xc6 })];
  const { search, onChange } = await open([...group, ...other]);
  fireEvent.change(search, { target: { value: "nsid=3" } });
  prompt("상태 1에서 2로 변경");
  expect(screen.getByRole("status")).toHaveTextContent("대상 1개");
  fireEvent.click(screen.getByRole("checkbox", { name: /opcode 0xC2 규칙 12개/ }));
  expect(screen.getByRole("status")).toHaveTextContent("대상 12개");
  expect(onChange).not.toHaveBeenCalled();
  fireEvent.click(apply());
  expect(onChange).toHaveBeenCalledOnce();
  expect(onChange).toHaveBeenCalledWith([
    ...group.map((item) => ({ ...item, state: 1, next_state: 2, source: "defined" })),
    ...other,
  ]);
});

it("blocks overlapping transitions and error responses, clearing bulk selection on draft changes", async () => {
  const { rerender, onChange } = await open([rule(1, { state: 1 }), rule(1, { state: 2 })]);
  prompt("항상 응답");
  expect(apply()).toBeDisabled();
  prompt("상태 3에서 응답");
  expect(apply()).toBeEnabled();
  fireEvent.click(screen.getByRole("checkbox"));
  expect(apply()).toBeDisabled();
  rerender(<SsdVendorEditor rules={[rule(1), rule(2, { status: 1, data: "" })]} onChange={onChange} />);
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  expect(screen.getByLabelText("동작 설명")).toHaveValue("");
  fireEvent.click(screen.getByRole("checkbox"));
  prompt("항상 2로 변경");
  expect(screen.getByRole("status")).toHaveTextContent("오류 응답 1개");
  expect(apply()).toBeDisabled();
  expect(onChange).not.toHaveBeenCalled();
});

it("does not render malformed draft fields or change incomplete opcode groups", async () => {
  const drafts = [null, 42, {}, { opcode: 194, state: {} }, { ...rule(2), cdw: [{}] }, rule(3)];
  const { onChange } = await open(drafts as SsdRule[]);
  expect(screen.getByRole("alert")).toHaveTextContent("형식이 잘못된 Vendor 규칙");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  prompt("항상 응답");
  expect(apply()).toBeDisabled();
  expect(onChange).not.toHaveBeenCalled();
});

it("keeps a full MiB Vendor response editable without displaying its payload", async () => {
  const length = 1024 ** 2;
  const data = "ab".repeat(length);
  const { onChange, container } = await open([rule(1, { length, data })]);
  expect(container.textContent).not.toContain("abababab");
  prompt("항상 1로 변경");
  fireEvent.click(apply());
  expect(onChange.mock.calls[0]?.[0][0]?.data).toBe(data);
});
