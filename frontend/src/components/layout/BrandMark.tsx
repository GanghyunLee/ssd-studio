/** SSD Studio mark: a drive outline with two data lanes and an activity bar. */
export function BrandMark({ size = 18 }: { size?: number }) {
  return (
    <svg
      className="ss-brand-mark"
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
    >
      <rect x="2.75" y="4.25" width="14.5" height="11.5" rx="2.25" stroke="currentColor" strokeWidth="1.5" />
      <path d="M6 8.25h3.5M6 11.5h6" stroke="var(--ss-accent)" strokeWidth="1.5" strokeLinecap="round" />
      <path d="M14.25 8v4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}
