import { Link } from "react-router";
import { Check, LogOut, Settings2 } from "lucide-react";
import { useT } from "./i18n";
import { usePreferenceChoices, type Preferences } from "./preferences";
import { useMenuButton } from "./useMenuButton";

export default function AccountMenu({
  username,
  preferences,
  onSignOut,
}: {
  username: string;
  preferences: Preferences;
  onSignOut: () => void;
}) {
  const t = useT();
  const choices = usePreferenceChoices(preferences);
  const { open, close, root, trigger, menu } = useMenuButton();
  return (
    <div className="account" ref={root}>
      <button
        {...trigger}
        className="avatar"
        title={t("accountMenu")}
        aria-label={t("accountMenu")}
        aria-controls="account-menu"
      >
        {username.slice(0, 1).toUpperCase()}
      </button>
      {open && (
        <div
          {...menu}
          id="account-menu"
          className="account-menu"
          aria-label={t("accountMenu")}
        >
          {choices.map((choice) => (
            <div key={choice.name} role="group" aria-label={choice.label}>
              <span className="account-menu-label">{choice.label}</span>
              <div className="account-options">
                {choice.options.map(({ value, label }) => (
                  <button
                    key={value}
                    role="menuitemradio"
                    tabIndex={-1}
                    aria-checked={choice.value === value}
                    onClick={() => {
                      choice.choose(value);
                      close();
                    }}
                  >
                    {label}
                    {choice.value === value && <Check size={13} />}
                  </button>
                ))}
              </div>
            </div>
          ))}
          <div className="account-actions">
            <Link
              to="/user-settings"
              role="menuitem"
              tabIndex={-1}
              onClick={close}
            >
              <Settings2 size={16} />
              {t("userSettings")}
            </Link>
            <button
              role="menuitem"
              tabIndex={-1}
              onClick={() => {
                close();
                onSignOut();
              }}
            >
              <LogOut size={16} />
              {t("signOut")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
