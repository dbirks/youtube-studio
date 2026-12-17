/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Backend origin for the /api and /healthz dev proxy. */
  readonly VITE_BACKEND_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
