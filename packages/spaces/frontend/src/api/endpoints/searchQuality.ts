/** The Space's search quality routes: test sets and search comparisons across endpoints. */
import { apiClient } from '../client'
import { dispositionFileName } from './benchmarks'
import type {
  Comparison,
  ComparisonMatrix,
  MeasuredEndpoint,
  TestSetRequest,
  TestSetSummary,
} from '../types/searchQuality'

const BASE = '/benchmarks/comparisons'

async function file(path: string): Promise<{ blob: Blob; fileName: string | null }> {
  const response = await apiClient.get(path, { responseType: 'blob' })
  return {
    blob: response.data,
    fileName: dispositionFileName(response.headers?.['content-disposition']),
  }
}

export const searchQualityApi = {
  measuredEndpoints: async (): Promise<MeasuredEndpoint[]> => {
    const response = await apiClient.get('/benchmarks/measured-endpoints')
    return response.data
  },

  listTestSets: async (): Promise<TestSetSummary[]> => {
    const response = await apiClient.get('/benchmarks/test-sets')
    return response.data
  },

  /** A set from one endpoint's questions. */
  createTestSet: async (slug: string, body: TestSetRequest): Promise<TestSetSummary> => {
    const response = await apiClient.post(`/benchmarks/endpoints/${slug}/test-sets`, body)
    return response.data
  },

  importTestSet: async (
    document: Record<string, unknown>,
    connectionId?: string,
  ): Promise<TestSetSummary> => {
    const response = await apiClient.post(
      '/benchmarks/test-sets/import',
      { document },
      { params: connectionId ? { connection_id: connectionId } : undefined },
    )
    return response.data
  },

  listComparisons: async (): Promise<Comparison[]> => {
    const response = await apiClient.get(BASE)
    return response.data
  },

  createComparison: async (body: {
    test_set_id: string
    targets: string[]
    name?: string
  }): Promise<Comparison> => {
    const response = await apiClient.post(BASE, body)
    return response.data
  },

  getComparison: async (id: string): Promise<Comparison> => {
    const response = await apiClient.get(`${BASE}/${id}`)
    return response.data
  },

  /** Question × endpoint without texts; `returned` adds what each search returned. */
  getMatrix: async (id: string, returned = false): Promise<ComparisonMatrix> => {
    const response = await apiClient.get(`${BASE}/${id}/questions`, {
      params: returned ? { returned: true } : undefined,
    })
    return response.data
  },

  /** The matrix with the question texts and the returned chunks' texts. */
  getMatrixTexts: async (id: string): Promise<ComparisonMatrix> => {
    const response = await apiClient.get(`${BASE}/${id}/texts`)
    return response.data
  },

  cancelComparison: async (id: string): Promise<Comparison> => {
    const response = await apiClient.post(`${BASE}/${id}/cancel`)
    return response.data
  },

  deleteComparison: async (id: string): Promise<void> => {
    await apiClient.delete(`${BASE}/${id}`)
  },

  downloadReport: (id: string) => file(`${BASE}/${id}/report.docx`),

  downloadExport: (id: string) => file(`${BASE}/${id}/export.xlsx`),
}
