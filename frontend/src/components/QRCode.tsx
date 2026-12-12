import QR from 'qrcode'
import { useEffect, useState } from 'react'

/** Renders a QR code locally (no third-party QR service sees the payment request). */
export function QRCode({ value, label }: { value: string; label: string }) {
  const [svg, setSvg] = useState<string>('')
  useEffect(() => {
    QR.toString(value, { type: 'svg', margin: 1, errorCorrectionLevel: 'M', color: { dark: '#0a0f1f', light: '#ffffff' } })
      .then(setSvg)
      .catch(() => setSvg(''))
  }, [value])
  if (!svg) return <div className="size-56 animate-pulse rounded-xl bg-ink-800" />
  return (
    <div role="img" aria-label={label} className="size-56 overflow-hidden rounded-xl bg-white p-2 [&_svg]:size-full"
      dangerouslySetInnerHTML={{ __html: svg }} />
  )
}
