import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { get, signIn, signOut, type User } from "./api";
import App from "./App";
import "./style.css";

const root = createRoot(document.getElementById("root")!);
const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 5_000 } } });

async function start() {
  try {
    await signIn();
  } catch {
    root.render(<div className="login"><h1>Wiki nghiệp vụ</h1>
      <p>Không kết nối được máy chủ đăng nhập (Keycloak). Nếu vừa khởi động, hãy đợi khoảng một phút rồi tải lại trang.</p>
      <button className="btn" onClick={() => location.reload()}>Tải lại</button></div>);
    return;
  }
  try {
    const me = await get<User>("/api/me");
    root.render(<QueryClientProvider client={client}><BrowserRouter><App me={me} /></BrowserRouter></QueryClientProvider>);
  } catch (e) {
    root.render(<div className="login"><h1>Wiki nghiệp vụ</h1><p>{(e as Error).message}</p>
      <button className="btn" onClick={signOut}>Đăng xuất</button></div>);
  }
}
start();
