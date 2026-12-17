import { lazy } from 'react';
import { Route, Routes } from 'react-router';

/* Every screen is its own lazy file (task requirement). */
const Home = lazy(() => import('./screens/home'));
const Capture = lazy(() => import('./screens/capture'));
const Review = lazy(() => import('./screens/review'));
const Compare = lazy(() => import('./screens/compare'));
const Versions = lazy(() => import('./screens/versions'));
const Narrate = lazy(() => import('./screens/narrate'));
const Publish = lazy(() => import('./screens/publish'));
const Library = lazy(() => import('./screens/library'));
const Publishing = lazy(() => import('./screens/publishing'));
const Settings = lazy(() => import('./screens/settings'));
const Conversation = lazy(() => import('./screens/conversation'));
const NotFound = lazy(() => import('./screens/not-found'));

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Home />} />
      <Route path="/capture" element={<Capture />} />
      <Route path="/projects/:projectId/review" element={<Review />} />
      <Route path="/projects/:projectId/compare" element={<Compare />} />
      <Route path="/projects/:projectId/versions" element={<Versions />} />
      <Route path="/projects/:projectId/narrate" element={<Narrate />} />
      <Route path="/projects/:projectId/publish" element={<Publish />} />
      <Route path="/library" element={<Library />} />
      <Route path="/publishing" element={<Publishing />} />
      <Route path="/settings" element={<Settings />} />
      <Route path="/settings/:section" element={<Settings />} />
      <Route path="/conversation" element={<Conversation />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
