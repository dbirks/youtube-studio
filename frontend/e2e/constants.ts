export const BASE_URL = 'http://127.0.0.1:4173';

export const DESKTOP_VIEWPORT = { width: 1440, height: 900 };
export const PHONE_VIEWPORT = { width: 390, height: 844 };

export const ROUTES = [
  '/',
  '/capture',
  '/projects/p1/review',
  '/projects/p1/compare',
  '/projects/p1/versions',
  '/projects/p1/narrate',
  '/projects/p1/publish',
  '/library',
  '/publishing',
  '/settings',
  '/settings/guidance',
  '/conversation',
] as const;

export const NOT_FOUND_ROUTE = '/definitely-not-a-route';
