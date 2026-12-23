import { createContext, useContext, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router";
import { accountUrl, signOut, type Role, type User } from "./api";
import Ask, { newChat, type Chat } from "./pages/Ask";
import { ReviewChanges } from "./pages/Changes";
import { DocumentList, DocumentView } from "./pages/Documents";
import { Gaps, Jobs } from "./pages/Operations";
import { UpdateDocument, VersionHistory } from "./pages/Versions";
import { WikiList, WikiView } from "./pages/Wiki";

const ROLES: Record<Role, string> = { viewer: "Người dùng", editor: "BA / Nghiệp vụ", admin: "Quản trị" };
const UserContext = createContext<User | null>(null);
export const useCanEdit = () => useContext(UserContext)!.role !== "viewer";

export default function App({ me }: { me: User }) {
  const [chat, setChat] = useState<Chat>(newChat); // giữ cuộc hỏi khi chuyển sang trang khác
  const editor = me.role !== "viewer";
  return (
    <UserContext value={me}>
      <div className="shell">
        <nav className="side">
          <div className="brand">Wiki nghiệp vụ</div>
          <NavLink to="/hoi">Hỏi đáp</NavLink>
          <NavLink to="/wiki">Wiki</NavLink>
          <NavLink to="/tai-lieu">Tài liệu</NavLink>
          {editor && <NavLink to="/tien-trinh">Tiến trình</NavLink>}
          {editor && <NavLink to="/con-thieu">Còn thiếu</NavLink>}
          <div className="who small">
            <a href={accountUrl()}>{me.username}</a> <span className="muted">{ROLES[me.role]}</span>
            <button className="link" onClick={signOut}>Đăng xuất</button>
          </div>
        </nav>
        <main>
          <Routes>
            <Route path="/hoi" element={<Ask chat={chat} setChat={setChat} />} />
            <Route path="/wiki" element={<WikiList />} />
            <Route path="/wiki/:slug" element={<WikiView />} />
            <Route path="/tai-lieu" element={<DocumentList />} />
            <Route path="/tai-lieu/:id" element={<DocumentView />} />
            {editor && <Route path="/tai-lieu/:id/cap-nhat" element={<UpdateDocument />} />}
            {editor && <Route path="/tai-lieu/:id/phien-ban" element={<VersionHistory />} />}
            {editor && <Route path="/thay-doi/:id" element={<ReviewChanges />} />}
            {editor && <Route path="/tien-trinh" element={<Jobs />} />}
            {editor && <Route path="/con-thieu" element={<Gaps />} />}
            <Route path="*" element={<Navigate to="/hoi" replace />} />
          </Routes>
        </main>
      </div>
    </UserContext>
  );
}
