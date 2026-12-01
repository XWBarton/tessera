import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Space, Typography, message, Dropdown } from 'antd'
import type { MenuProps } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { useSpecimens } from '../hooks/useSpecimens'
import SpecimenTable from '../components/specimens/SpecimenTable'
import SpecimenFilters from '../components/specimens/SpecimenFilters'
import type { SpecimenFilters as Filters } from '../types'
import { bulkDownloadLabels, ZPL_TEMPLATE_OPTIONS } from '../api/specimens'
import type { ZplTemplate } from '../api/specimens'

export default function SpecimensPage() {
  const navigate = useNavigate()
  const [filters, setFilters] = useState<Filters>({
    skip: 0,
    limit: 50,
    sort_by: 'created_at',
    sort_dir: 'desc',
  })
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const { data, isLoading } = useSpecimens(filters)

  const handleFiltersChange = (newFilters: Partial<Filters>) => {
    setFilters((prev) => ({ ...prev, ...newFilters, skip: 0 }))
  }

  const handlePageChange = (page: number, pageSize: number) => {
    setFilters((prev) => ({ ...prev, skip: (page - 1) * pageSize, limit: pageSize }))
  }

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          marginBottom: 16,
          alignItems: 'center',
        }}
      >
        <Typography.Title level={3} style={{ margin: 0 }}>
          Tubes
        </Typography.Title>
        <Space>
          {selectedIds.length > 0 && (
            <>
              <Dropdown
                menu={{
                  items: ZPL_TEMPLATE_OPTIONS.map((t) => ({
                    key: t.value,
                    label: (
                      <span>
                        <strong>{t.label}</strong>
                        <span style={{ color: '#888', marginLeft: 8, fontSize: 12 }}>{t.description}</span>
                      </span>
                    ),
                    onClick: () =>
                      bulkDownloadLabels(selectedIds, 'zpl', t.value as ZplTemplate).then(() =>
                        message.success(`${t.label} ZPL labels downloaded`)
                      ),
                  })) satisfies MenuProps['items'],
                }}
              >
                <Button>ZPL Labels ({selectedIds.length}) ▾</Button>
              </Dropdown>
              <Button
                onClick={() =>
                  bulkDownloadLabels(selectedIds, 'csv').then(() =>
                    message.success('CSV labels downloaded')
                  )
                }
              >
                CSV Labels ({selectedIds.length})
              </Button>
            </>
          )}
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => navigate('/specimens/new')}
          >
            New Tube
          </Button>
        </Space>
      </div>
      <SpecimenFilters onFiltersChange={handleFiltersChange} />
      <SpecimenTable
        data={data}
        loading={isLoading}
        onPageChange={handlePageChange}
        onSelectionChange={setSelectedIds}
        sortBy={filters.sort_by}
        sortDir={filters.sort_dir}
        onSortChange={(sort_by, sort_dir) =>
          setFilters((prev) => ({ ...prev, sort_by, sort_dir, skip: 0 }))
        }
        speciesFiltered={
          !!(filters.species_id || filters.genus || filters.family || filters.life_stage ||
            filters.sex || filters.confidence)
        }
        currentPage={Math.floor((filters.skip || 0) / (filters.limit || 50)) + 1}
        pageSize={filters.limit || 50}
      />
    </div>
  )
}
