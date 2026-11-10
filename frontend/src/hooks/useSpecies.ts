import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { getSpecies, createSpecies, updateSpecies, deleteSpecies } from '../api/species'
import type { SpeciesInput } from '../api/species'

export const useSpecies = (q?: string, sort: 'name' | 'usage' = 'name') =>
  useQuery({
    queryKey: ['species', q, sort],
    queryFn: () => getSpecies(q, sort),
  })

export const useCreateSpecies = () => {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: createSpecies,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['species'] }),
  })
}

export const useUpdateSpecies = (id: number) => {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: SpeciesInput) => updateSpecies(id, data),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['species'] }),
  })
}

export const useDeleteSpecies = () => {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: deleteSpecies,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['species'] }),
  })
}
