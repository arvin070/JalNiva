import { lazy, Suspense, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { AuthProvider } from "./auth/AuthContext";
import { ProtectedRoute } from "./auth/ProtectedRoute";
import { Loading } from "./components/kit";
import { Layout } from "./components/Layout";
import { AuditPage } from "./pages/AuditPage";
import { DashboardPage } from "./pages/DashboardPage";
import { HydrologyPage } from "./pages/HydrologyPage";
import { LoginPage } from "./pages/LoginPage";
import { MembersPage } from "./pages/MembersPage";
import { ProfilePage } from "./pages/ProfilePage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { RegisterPage } from "./pages/RegisterPage";
import { ProjectProvider } from "./project/ProjectContext";

// Map (MapLibre) and 3D (Three.js) screens are large: they load on demand.
const named = <K extends string>(p: Promise<Record<K, React.ComponentType>>, k: K) => p.then((m) => ({ default: m[k] }));
const ModelPage = lazy(() => named(import("./pages/ModelPage"), "ModelPage"));
const MapPage = lazy(() => named(import("./pages/MapPage"), "MapPage"));
const WatershedsPage = lazy(() => named(import("./pages/WatershedsPage"), "WatershedsPage"));
const SuitabilityPage = lazy(() => named(import("./pages/SuitabilityPage"), "SuitabilityPage"));
const ComparePage = lazy(() => named(import("./pages/ComparePage"), "ComparePage"));
const RiskLandPage = lazy(() => named(import("./pages/RiskLandPage"), "RiskLandPage"));
const EngineeringPage = lazy(() => named(import("./pages/EngineeringPage"), "EngineeringPage"));
const BudgetPage = lazy(() => named(import("./pages/BudgetPage"), "BudgetPage"));
const DocumentsPage = lazy(() => named(import("./pages/DocumentsPage"), "DocumentsPage"));
const PermitsPage = lazy(() => named(import("./pages/PermitsPage"), "PermitsPage"));
const ReportsPage = lazy(() => named(import("./pages/ReportsPage"), "ReportsPage"));
const AssistantPage = lazy(() => named(import("./pages/AssistantPage"), "AssistantPage"));
const FieldAppPage = lazy(() => named(import("./pages/FieldAppPage"), "FieldAppPage"));
const FieldPage = lazy(() => named(import("./pages/FieldPage"), "FieldPage"));

const L = ({ children }: { children: ReactNode }) => <Suspense fallback={<Loading label="Loading screen…" />}>{children}</Suspense>;

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
          {/* offline field app: usable without a session; syncing needs one */}
          <Route path="/field-app" element={<L><FieldAppPage /></L>} />
          <Route element={<ProtectedRoute><ProjectProvider><Layout /></ProjectProvider></ProtectedRoute>}>
            <Route index element={<DashboardPage />} />
            <Route path="projects" element={<ProjectsPage />} />
            <Route path="assistant" element={<L><AssistantPage /></L>} />
            <Route path="map" element={<L><MapPage /></L>} />
            <Route path="watersheds" element={<L><WatershedsPage /></L>} />
            <Route path="hydrology" element={<HydrologyPage />} />
            <Route path="suitability" element={<L><SuitabilityPage /></L>} />
            <Route path="compare" element={<L><ComparePage /></L>} />
            <Route path="risk" element={<L><RiskLandPage /></L>} />
            <Route path="engineering" element={<L><EngineeringPage /></L>} />
            <Route path="model" element={<L><ModelPage /></L>} />
            <Route path="budget" element={<L><BudgetPage /></L>} />
            <Route path="field" element={<L><FieldPage /></L>} />
            <Route path="documents" element={<L><DocumentsPage /></L>} />
            <Route path="permits" element={<L><PermitsPage /></L>} />
            <Route path="reports" element={<L><ReportsPage /></L>} />
            <Route path="members" element={
              <ProtectedRoute permission="users:invite"><MembersPage /></ProtectedRoute>} />
            <Route path="audit" element={
              <ProtectedRoute permission="audit:read"><AuditPage /></ProtectedRoute>} />
            <Route path="profile" element={<ProfilePage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}
