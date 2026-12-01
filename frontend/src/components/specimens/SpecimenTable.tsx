import { Table, Tag, Button, Space, Tooltip } from 'antd'
import { EyeOutlined, EditOutlined, LockOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import type { SortOrder } from 'antd/es/table/interface'
import type { Specimen, SpecimenList } from '../../types'

const CONFIDENCE_COLORS: Record<string, string> = {
  Confirmed: 'green',
  Probable: 'blue',
  Possible: 'orange',
  Unknown: 'default',
}

interface Props {
  data?: SpecimenList
  loading: boolean
  onPageChange: (page: number, pageSize: number) => void
  onSelectionChange: (ids: number[]) => void
  currentPage: number
  pageSize: number
  sortBy?: string
  sortDir?: string
  onSortChange?: (sortBy: string, sortDir: 'asc' | 'desc') => void
  /** Species/genus/stage/sex/confidence filters are active, so the count column means "matching" */
  speciesFiltered?: boolean
}

export default function SpecimenTable({
  data,
  loading,
  onPageChange,
  onSelectionChange,
  currentPage,
  pageSize,
  sortBy,
  sortDir,
  onSortChange,
  speciesFiltered,
}: Props) {
  const navigate = useNavigate()
  const sortOrderFor = (key: string): SortOrder =>
    sortBy === key ? (sortDir === 'asc' ? 'ascend' : 'descend') : null

  const columns = [
    {
      title: 'Code',
      dataIndex: 'specimen_code',
      key: 'specimen_code',
      sorter: true,
      sortOrder: sortOrderFor('specimen_code'),
      render: (c: string, r: Specimen) =>
        r.restricted ? (
          <Space size={4}>
            <LockOutlined style={{ color: '#faad14' }} />
            <a onClick={() => navigate(`/specimens/${r.id}`)}>{c}</a>
          </Space>
        ) : (
          <a onClick={() => navigate(`/specimens/${r.id}`)}>{c}</a>
        ),
    },
    {
      title: 'Project',
      key: 'project',
      render: (_: unknown, r: Specimen) =>
        r.project ? (
          <Space size={4}>
            {r.project.is_protected && <LockOutlined style={{ color: '#faad14' }} />}
            <Tag color="green">{r.project.code}</Tag>
          </Space>
        ) : '—',
    },
    {
      title: 'Date',
      key: 'collection_date',
      sorter: true,
      sortOrder: sortOrderFor('collection_date'),
      render: (_: unknown, r: Specimen) => {
        if (r.restricted) return <Tooltip title="Access restricted"><span style={{ color: '#bbb' }}>—</span></Tooltip>
        if (!r.collection_date) return '—'
        if (r.collection_date_end && r.collection_date_end !== r.collection_date)
          return `${r.collection_date} – ${r.collection_date_end}`
        return r.collection_date
      },
    },
    {
      title: 'Collector',
      key: 'collector',
      render: (_: unknown, r: Specimen) => {
        if (r.restricted) return <Tooltip title="Access restricted"><span style={{ color: '#bbb' }}>—</span></Tooltip>
        return r.collector?.full_name || r.collector_name || <em style={{ color: '#bbb' }}>Unknown</em>
      },
    },
    {
      title: 'Species',
      key: 'species',
      render: (_: unknown, r: Specimen) => {
        if (r.restricted) return <Tooltip title="Access restricted"><span style={{ color: '#bbb' }}>—</span></Tooltip>
        if (r.species_associations.length === 0) return '—'
        const seen = new Set<string>()
        const unique = r.species_associations.filter((a) => {
          const name = a.species?.scientific_name || ''
          if (!name || seen.has(name)) return false
          seen.add(name)
          return true
        })
        return (
          <div style={{ overflowX: 'auto', whiteSpace: 'nowrap', maxWidth: 240 }}>
            <Space size={4} wrap={false}>
              {unique.map((a) => (
                <Tag key={a.id} color={CONFIDENCE_COLORS[a.confidence]} style={{ margin: 0 }}>
                  <em>{a.species?.scientific_name}</em>
                </Tag>
              ))}
            </Space>
          </div>
        )
      },
    },
    {
      title: (
        <Tooltip
          title={
            speciesFiltered
              ? 'Individuals in the tube matching the species, life stage, sex and confidence filters'
              : 'Individuals in the tube across all species'
          }
        >
          {speciesFiltered ? 'Matching' : 'Individuals'}
        </Tooltip>
      ),
      key: 'matching_count',
      align: 'right' as const,
      width: 110,
      sorter: true,
      sortDirections: ['descend', 'ascend'] as SortOrder[],
      sortOrder: sortOrderFor('matching_count'),
      render: (_: unknown, r: Specimen) =>
        r.restricted || r.matching_count == null ? '—' : r.matching_count,
    },
    {
      title: 'Storage',
      key: 'storage',
      render: (_: unknown, r: Specimen) => {
        if (r.restricted) return <Tooltip title="Access restricted"><span style={{ color: '#bbb' }}>—</span></Tooltip>
        if (!r.storage_tray) return '—'
        return `${r.storage_tray.unit?.name ? `${r.storage_tray.unit.name} / ` : ''}${r.storage_tray.name}${r.storage_position != null ? ` / ${r.storage_position}` : ''}`
      },
    },
    {
      title: 'Actions',
      key: 'actions',
      render: (_: unknown, r: Specimen) => (
        <Space>
          <Button
            size="small"
            icon={<EyeOutlined />}
            onClick={() => navigate(`/specimens/${r.id}`)}
          >
            View
          </Button>
          {!r.restricted && (
            <Button
              size="small"
              icon={<EditOutlined />}
              onClick={() => navigate(`/specimens/${r.id}/edit`)}
            >
              Edit
            </Button>
          )}
        </Space>
      ),
    },
  ]

  return (
    <Table
      dataSource={data?.items}
      columns={columns}
      rowKey="id"
      loading={loading}
      onChange={(_pagination, _filters, sorter) => {
        if (!onSortChange || Array.isArray(sorter)) return
        // Clearing a column's sort falls back to newest first
        if (!sorter.order || !sorter.columnKey) onSortChange('created_at', 'desc')
        else onSortChange(String(sorter.columnKey), sorter.order === 'ascend' ? 'asc' : 'desc')
      }}
      rowSelection={{
        type: 'checkbox',
        onChange: (_, rows) => onSelectionChange(rows.map((r) => r.id)),
        getCheckboxProps: (r) => ({ disabled: !!r.restricted }),
      }}
      pagination={{
        current: currentPage,
        pageSize,
        total: data?.total,
        showSizeChanger: true,
        showTotal: (total) => `${total} tubes`,
        onChange: onPageChange,
      }}
    />
  )
}
