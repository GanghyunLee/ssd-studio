import { Activity, FileInput, HardDrive, Server } from "lucide-react";
import { IconButton } from "../ui/Button";

export type CaptureSource = "capture" | "remote" | "collector" | "trace";

export function SsdCaptureControls({ onSelect }: { onSelect: (source: CaptureSource) => void }) {
  return <>
    <div className="ss-ssd-controls" role="group" aria-label="응답 캡처">
      <span>응답 캡처</span>
      <IconButton className="ss-ssd-device" label="로컬 응답 캡처" icon={<HardDrive size={17} />}
        onClick={() => onSelect("capture")} />
      <IconButton className="ss-ssd-device" label="SSH 응답 캡처" icon={<Server size={16} />}
        onClick={() => onSelect("remote")} />
    </div>
    <div className="ss-ssd-controls" role="group" aria-label="명령 녹화">
      <span>명령 녹화</span>
      <IconButton label="명령 녹화 세션" icon={<Activity size={17} />} onClick={() => onSelect("collector")} />
      <IconButton label="외부 명령 기록 가져오기" icon={<FileInput size={17} />} onClick={() => onSelect("trace")} />
    </div>
  </>;
}
