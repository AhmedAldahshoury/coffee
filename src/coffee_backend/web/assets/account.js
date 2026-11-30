async function preparePhoto(file) {
  if (file.size > 10 * 1024 * 1024) throw new Error("Choose a photo smaller than 10 MB.");
  const image = await createImageBitmap(file);
  const canvas = document.createElement("canvas");
  try {
    const scale = Math.min(1, 256 / Math.max(image.width, image.height));
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const drawing = canvas.getContext("2d");
    drawing.fillStyle = "#fff";
    drawing.fillRect(0, 0, canvas.width, canvas.height);
    drawing.drawImage(image, 0, 0, canvas.width, canvas.height);
  } finally {
    image.close();
  }
  for (const quality of [0.88, 0.72, 0.54]) {
    const photo = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    if (photo && photo.size <= 48 * 1024) return photo;
  }
  throw new Error("This photo could not be reduced to the profile size. Choose a smaller image.");
}

export function setupAccountPage({ request, byId, make, notice, changePassword }) {
  function avatar(profile, path) {
    const name = profile.name ?? profile.email;
    const initials = name.trim().split(/\s+/).slice(0, 2).map((part) => [...part][0]).join("");
    const holder = make("div");
    const placeholder = make("span", "profile-avatar profile-avatar-placeholder", initials.toUpperCase());
    placeholder.setAttribute("aria-hidden", "true");
    holder.append(placeholder);
    if (profile.has_photo) {
      request(path, { image: true }).then((photo) => {
        if (!holder.isConnected) return;
        const img = make("img", "profile-avatar");
        img.alt = "";
        const objectUrl = URL.createObjectURL(photo);
        const release = () => URL.revokeObjectURL(objectUrl);
        img.addEventListener("load", release, { once: true });
        img.addEventListener("error", release, { once: true });
        img.src = objectUrl;
        holder.replaceChildren(img);
      }).catch(() => {});
    }
    return holder;
  }

  function showProfile(profile) {
    byId("display-name").value = profile.name ?? "";
    byId("profile-email").textContent = profile.email;
    byId("account-name").textContent = profile.name ?? profile.email;
    byId("profile-avatar").replaceChildren(avatar(profile, "/account/photo"));
    byId("remove-photo").hidden = !profile.has_photo;
  }

  async function run(button, action, message, noticeId = "profile-notice") {
    button.disabled = true;
    notice(noticeId, "");
    try {
      await action();
      notice(noticeId, message);
    } catch (error) {
      notice(noticeId, error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  function connectionButton(label, action, message) {
    const button = make("button", "button secondary", label);
    button.type = "button";
    button.addEventListener("click", () => run(button, action, message));
    return button;
  }

  function renderConnections(target, entries, incoming) {
    if (!entries.length) {
      target.replaceChildren(make("li", "muted", incoming ? "No new invitations." : "No connected members yet."));
      return;
    }
    const rows = entries.map(({ id, member }) => {
      const row = make("li");
      const label = make("span", "", member.name ?? member.email);
      const path = `/account/connections/${encodeURIComponent(id)}`;
      row.append(avatar(member, `/account/members/${encodeURIComponent(member.id)}/photo`), label);
      if (incoming) {
        row.append(connectionButton("Accept", async () => {
          await request(`${path}/accept`, { method: "POST" });
          await loadConnections();
        }, "Invitation accepted."));
      }
      row.append(connectionButton(incoming ? "Decline" : "Disconnect", async () => {
        await request(path, { method: "DELETE" });
        await loadConnections();
      }, incoming ? "Invitation declined." : "Connection removed."));
      return row;
    });
    target.replaceChildren(...rows);
  }

  async function loadConnections() {
    const connections = await request("/account/connections");
    renderConnections(byId("incoming-invites"), connections.incoming, true);
    renderConnections(byId("connected-members"), connections.members, false);
  }

  byId("profile-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const name = byId("display-name").value.trim() || null;
    run(event.submitter, async () => {
      showProfile(await request("/account", { method: "PATCH", json: { name } }));
    }, "Display name saved.");
  });

  byId("change-password-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const newPassword = byId("account-new-password").value;
    const noticeId = "account-password-notice";
    if (newPassword !== byId("account-confirm-password").value) {
      notice(noticeId, "The passwords must match.", true);
      return;
    }
    run(event.submitter, async () => {
      await changePassword({
        current_password: byId("account-current-password").value,
        new_password: newPassword,
      });
      event.target.reset();
    }, "Password changed. Your other sessions were signed out.", noticeId);
  });

  byId("photo-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = byId("profile-photo");
    if (!input.files.length) return;
    run(event.submitter, async () => {
      const form = new FormData();
      form.append("file", await preparePhoto(input.files[0]), "profile.jpg");
      showProfile(await request("/account/photo", { method: "PUT", form }));
      input.value = "";
    }, "Profile photo saved.");
  });

  byId("remove-photo").addEventListener("click", (event) => {
    run(event.currentTarget, async () => {
      showProfile(await request("/account/photo", { method: "DELETE" }));
    }, "Profile photo removed.");
  });

  byId("invite-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = byId("invite-email");
    const email = input.value.trim();
    run(event.submitter, async () => {
      await request("/account/invitations", { json: { email } });
      input.value = "";
      await loadConnections();
    }, "If the address belongs to an account, the invitation will appear on their Account page.");
  });

  return async () => {
    try {
      const [profile] = await Promise.all([request("/account"), loadConnections()]);
      showProfile(profile);
    } catch (error) {
      notice("profile-notice", error.message, true);
    }
  };
}
