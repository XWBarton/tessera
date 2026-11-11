import { useEffect, useMemo, useState } from 'react'
import { Modal, Typography, Tag, Space } from 'antd'
import { MapContainer, TileLayer, LayersControl, CircleMarker, Circle, GeoJSON, Tooltip, useMap } from 'react-leaflet'
import L from 'leaflet'
import type { SiteBoundary, SiteDuplicateMatch } from '../../types'
import 'leaflet/dist/leaflet.css'

const NEW_COLOR = '#d4380d'
const MATCH_COLOR = '#1565c0'
const SELECTED_COLOR = '#722ed1'

type Footprint = { lat: number; lon: number; radius_m?: number | null; boundary?: SiteBoundary | null }

function footprintBounds(f: Footprint): L.LatLngBounds {
  if (f.boundary) return L.geoJSON({ type: 'Feature', properties: {}, geometry: f.boundary } as GeoJSON.Feature).getBounds()
  // toBounds takes the box's side length, so double the radius; a bare point gets a ~200 m box
  return L.latLng(f.lat, f.lon).toBounds(Math.max((f.radius_m ?? 0) * 2, 200))
}

function FitTo({ bounds }: { bounds: L.LatLngBounds | null }) {
  const map = useMap()
  useEffect(() => {
    const t = setTimeout(() => {
      map.invalidateSize()
      if (bounds?.isValid()) map.fitBounds(bounds.pad(0.15), { maxZoom: 17 })
    }, 150)
    return () => clearTimeout(t)
  }, [map, bounds])
  return null
}

function FootprintLayer({ f, color, label, weight = 2 }: { f: Footprint; color: string; label: string; weight?: number }) {
  const tip = <Tooltip sticky>{label}</Tooltip>
  if (f.boundary) {
    return (
      <GeoJSON
        key={`${label}-${color}-${weight}`}
        data={{ type: 'Feature', properties: {}, geometry: f.boundary } as GeoJSON.Feature}
        style={{ color, weight, fillColor: color, fillOpacity: 0.15 }}
      >
        {tip}
      </GeoJSON>
    )
  }
  if (f.radius_m) {
    return (
      <Circle center={[f.lat, f.lon]} radius={f.radius_m} pathOptions={{ color, weight, fillColor: color, fillOpacity: 0.15 }}>
        {tip}
      </Circle>
    )
  }
  return (
    <CircleMarker center={[f.lat, f.lon]} radius={8} pathOptions={{ fillColor: color, color: '#fff', weight: 2, fillOpacity: 0.9 }}>
      {tip}
    </CircleMarker>
  )
}

/** Shows the site being added next to the existing sites flagged as similar, so the user can
 *  judge whether they really are the same place. */
export default function DuplicateCompareMap({ open, onClose, proposed, proposedName, matches }: {
  open: boolean
  onClose: () => void
  proposed: Footprint | null
  proposedName: string
  matches: SiteDuplicateMatch[]
}) {
  const [selectedId, setSelectedId] = useState<number | null>(null)
  useEffect(() => { if (!open) setSelectedId(null) }, [open])

  const located = useMemo(
    () => matches.filter((m) => m.site.lat != null && m.site.lon != null),
    [matches],
  )
  const unlocated = matches.filter((m) => m.site.lat == null || m.site.lon == null)
  const toFootprint = (m: SiteDuplicateMatch): Footprint => ({
    lat: m.site.lat!, lon: m.site.lon!, radius_m: m.site.radius_m, boundary: m.site.boundary,
  })

  const bounds = useMemo(() => {
    const sel = located.find((m) => m.site.id === selectedId)
    const parts: Footprint[] = sel ? [toFootprint(sel)] : [...located.map(toFootprint)]
    if (proposed) parts.push(proposed)
    if (!parts.length) return null
    return parts.slice(1).reduce((b, f) => b.extend(footprintBounds(f)), footprintBounds(parts[0]))
  }, [located, proposed, selectedId])

  const nothingToShow = !proposed && located.length === 0

  return (
    <Modal title="Compare with similar sites" open={open} onCancel={onClose} footer={null} width={820} zIndex={1200} destroyOnClose>
      {nothingToShow ? (
        <Typography.Text type="secondary">
          Neither this site nor the similar ones have a location yet, so there is nothing to draw.
        </Typography.Text>
      ) : (
        <MapContainer center={[0, 0]} zoom={2} style={{ height: 440, width: '100%', borderRadius: 8 }}>
          <LayersControl position="topright">
            <LayersControl.BaseLayer checked name="Street">
              <TileLayer
                attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
                url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
              />
            </LayersControl.BaseLayer>
            <LayersControl.BaseLayer name="Satellite">
              <TileLayer
                attribution='Tiles &copy; Esri &mdash; Source: Esri, i-cubed, USDA, USGS, AEX, GeoEye, Getmapping, Aerogrid, IGN, IGP, UPR-EGP, and the GIS User Community'
                url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
              />
            </LayersControl.BaseLayer>
          </LayersControl>
          <FitTo bounds={bounds} />
          {located.map((m) => {
            const sel = m.site.id === selectedId
            return (
              <FootprintLayer
                key={m.site.id}
                f={toFootprint(m)}
                color={sel ? SELECTED_COLOR : MATCH_COLOR}
                weight={sel ? 3 : 2}
                label={m.site.path}
              />
            )
          })}
          {proposed && <FootprintLayer f={proposed} color={NEW_COLOR} weight={3} label={`${proposedName || 'This site'} (new)`} />}
        </MapContainer>
      )}

      <Space wrap style={{ marginTop: 12 }}>
        <Tag color={NEW_COLOR}>{proposedName || 'This site'}{proposed ? '' : ' (no location yet)'}</Tag>
        {located.map((m) => (
          <Tag
            key={m.site.id}
            color={m.site.id === selectedId ? SELECTED_COLOR : MATCH_COLOR}
            style={{ cursor: 'pointer' }}
            onClick={() => setSelectedId(m.site.id === selectedId ? null : m.site.id)}
          >
            {m.site.path}
            {m.distance_m != null && ` · ${m.distance_m >= 1000 ? `${(m.distance_m / 1000).toFixed(1)} km` : `${Math.round(m.distance_m)} m`}`}
          </Tag>
        ))}
      </Space>
      <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8, marginBottom: 0 }}>
        Click a site to zoom to it alongside the new one; click again to show everything.
        {unlocated.length > 0 && ` No location to draw for: ${unlocated.map((m) => m.site.path).join(', ')}.`}
      </Typography.Paragraph>
    </Modal>
  )
}
