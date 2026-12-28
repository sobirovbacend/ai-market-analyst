import "@fontsource-variable/golos-text";
import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Analytics } from "./Analytics";
import { api, ApiError, rememberUser, type Overview, type User } from "./api";
import { Home } from "./Home";
import { Login } from "./Login";
import { Offers } from "./Offers";
import { Pricing } from "./Pricing";
import { ProductPage } from "./ProductPage";
import { ProductForm, ProductImport, Products } from "./Products";
import { ReportPage, Reports } from "./Reports";
import { Review } from "./Review";
import { Sources } from "./Sources";
import "./styles.css";

const NAV: [path: string, title: string][] = [
  ["", "Narxlar"], ["raqobatchilar", "Raqobatchilar"], ["mahsulotlar", "Mahsulotlarim"],
  ["tasdiqlash", "Tasdiqlash"], ["hisobotlar", "Hisobotlar"],
];
const PARENT: Record<string, string> = { kanallar: "raqobatchilar", yangiliklar: "raqobatchilar", analitika: "hisobotlar" };

function useRoute(): string[] {
  const read = () => window.location.hash.replace(/^#\/?/, "").split("?")[0].split("/");
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const change = () => { setRoute(read()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  return route;
}

function Page({ route: [section, id, action] }: { route: string[] }) {
  const number = /^\d+$/.test(id ?? "") ? Number(id) : null;
  if (section === "") return <Pricing />;
  if (section === "mahsulotlar") {
    if (id === "yangi") return <ProductForm key="new" />;
    if (id === "fayl") return <ProductImport />;
    if (number && action === "tahrir") return <ProductForm key={number} id={number} />;
    if (number) return <ProductPage key={number} id={number} />;
    return <Products />;
  }
  if (section === "tasdiqlash") return <Review />;
  if (section === "raqobatchilar") return <Offers />;
  if (section === "yangiliklar") return <Home />;
  if (section === "kanallar") return <Sources />;
  if (section === "analitika") return <Analytics />;
  if (section === "hisobotlar") return number ? <ReportPage key={number} id={number} /> : <Reports />;
  return <p>Bunday sahifa yo'q. <a href="#/">Bosh sahifaga qaytish</a></p>;
}

function Shell({ user, onSignedOut }: { user: User; onSignedOut: () => void }) {
  const route = useRoute();
  const [waiting, setWaiting] = useState(0);
  const [error, setError] = useState("");
  const section = PARENT[route[0]] ?? route[0];
  const title = NAV.find(([path]) => path === section)?.[1] ?? "Bozor tahlilchisi";

  useEffect(() => { document.title = `${title} – Bozor tahlilchisi`; }, [title]);
  useEffect(() => {
    const count = () => api<Overview>("/overview").then((o) => setWaiting(o.pending_matches + o.pending_prices)).catch(() => undefined);
    count();
    window.addEventListener("review-changed", count);
    return () => window.removeEventListener("review-changed", count);
  }, [route[0]]);

  async function signOut() {
    try {
      await api("/logout", "POST");
      onSignedOut();
    } catch (exc) {
      setError((exc as ApiError).message);
    }
  }

  return (
    <>
      <header className="bar">
        <strong>Bozor tahlilchisi</strong>
        <nav aria-label="Sahifalar">
          {NAV.map(([path, name]) => (
            <a key={path} href={`#/${path}`} aria-current={section === path ? "page" : undefined}>
              {name}{path === "tasdiqlash" && waiting > 0 && <span className="count">{waiting}</span>}
            </a>
          ))}
        </nav>
        <span className="who">{user.username}</span>
        <button className="link-button" onClick={signOut}>Chiqish</button>
      </header>
      <main className="home">
        {error && <p className="error" role="alert">{error}</p>}
        <Page route={route} />
      </main>
    </>
  );
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    api<User>("/me")
      .then((found) => setUser(rememberUser(found)))
      .catch((exc: ApiError) => {
        if (exc.status !== 401) setError(exc.message);
      })
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  const signedOut = useCallback(() => setUser(null), []);
  useEffect(() => {
    window.addEventListener("signed-out", signedOut);
    return () => window.removeEventListener("signed-out", signedOut);
  }, [signedOut]);

  if (loading) return <p className="notice" role="status">Yuklanmoqda...</p>;
  if (error)
    return (
      <div className="notice" role="alert">
        <p>{error}</p>
        <button className="button" onClick={load}>Qayta urinish</button>
      </div>
    );
  return user ? <Shell user={user} onSignedOut={signedOut} /> : <Login onSignedIn={(u) => setUser(rememberUser(u))} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
