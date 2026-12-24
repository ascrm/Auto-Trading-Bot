import { Suspense, lazy } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Toaster } from "sonner";
import { AppShell } from "@/components/layout/AppShell";
import { TerminalPage } from "@/pages/TerminalPage";

const BacktestPage = lazy(() =>
  import("@/pages/BacktestPage").then((m) => ({ default: m.BacktestPage }))
);
const RecordsPage = lazy(() =>
  import("@/pages/RecordsPage").then((m) => ({ default: m.RecordsPage }))
);
const SettingsPage = lazy(() =>
  import("@/pages/SettingsPage").then((m) => ({ default: m.SettingsPage }))
);

function PageFallback() {
  return (
    <div className="flex h-full items-center justify-center text-sm text-muted">
      页面加载中...
    </div>
  );
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<Navigate to="/terminal" replace />} />
            <Route path="/terminal" element={<TerminalPage />} />
            <Route
              path="/backtest"
              element={
                <Suspense fallback={<PageFallback />}>
                  <BacktestPage />
                </Suspense>
              }
            />
            <Route
              path="/records"
              element={
                <Suspense fallback={<PageFallback />}>
                  <RecordsPage />
                </Suspense>
              }
            />
            <Route
              path="/settings"
              element={
                <Suspense fallback={<PageFallback />}>
                  <SettingsPage />
                </Suspense>
              }
            />
            <Route path="*" element={<Navigate to="/terminal" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
      <Toaster
        position="bottom-right"
        theme="dark"
        richColors
        toastOptions={{
          style: {
            background: "#1C222B",
            border: "1px solid #242B35",
            color: "#EAECEF",
            fontSize: "13px",
          },
        }}
      />
    </QueryClientProvider>
  );
}

export default App;
