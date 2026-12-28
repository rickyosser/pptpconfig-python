# RPM Spec file for PPTPConfig Python GTK3 Port
#
# Build with: rpmbuild -bb pptpconfig-python.spec
# or via:    make rpm (from the python/ directory)

Name:           pptpconfig-python
Version:        @VERSION@
Release:        @RELEASE@%{?dist}
Summary:        PPTP Client Tunnel Configuration GUI (Python GTK3 port)

BuildArch:      noarch

License:        GPL-2.0-or-later
URL:            http://quozl.netrek.org/pptp/pptpconfig/

# Source0 = main tarball (contains: .py, .ui, pixmaps/*.xpm, docs)
# Source1+   = ancillary files copied by make rpm into SOURCES/
Source0:        %{name}-%{version}.tar.gz
Source1:        pptpconfig.desktop
Source2:        pptpconfig-wrapper.sh
Source3:        pptpconfig.policy
Source4:        pptpconfig-modules.conf

# ── Runtime dependencies ─────────────────────────────────────
Requires:       python3 >= 3.6
Requires:       python3-gobject
Requires:       gtk3
Requires:       ppp >= 2.4.2
Requires:       pptp >= 1.2.0
Requires:       iproute
Requires:       polkit
# firewalld is required for firewall-cmd in %post to open GRE protocol permanently
Requires:       firewalld

# ── Build dependencies ─────────────────────────────────────
BuildRequires:  desktop-file-utils

# ── Deprecate / replace old PHP-based pptpconfig ──────────────────
# The old pptpconfig package (PHP-GTK version) is superseded by our Python port.
# Its dependency on php4-pcntl-gtk (no longer available) will be auto-cleaned
# by dnf once pptpconfig-20060821 is removed via the Obsoletes: above.
# We do NOT obsolete php4-pcntl-gtk here — doing so confuses dnf's resolver
# because it tries to remove the dependency before removing the package that needs it.
Obsoletes:      pptpconfig < 20270101
Conflicts:      pptpconfig < 20270101
Obsoletes:      php4-pcntl-gtk < 2.0
Obsoletes:      php4-pcntl < 5.0
Provides:       pptpconfig = %{version}-%{release}
# Prevent side-by-side installation with rpm -ivh.

%description
Graphical user interface for PPTP Client configuration and management,
written in Python with GTK3.

This is a modern port of the original PHP-GTK PPTPConfig application.
Supports configuration of tunnels, starting, stopping, catching debug
output from pppd, DNS and routing changes.

Features:
- JSON-based tunnel configuration (with migration from PHP-serialized format)
- GTK3 notebook UI: Server, Routing, DNS, Encryption, Misc tabs
- Logging window with live pppd output capture
- Multiple routing modes: Interface Only, Client to LAN, LAN to LAN, All to Tunnel
- iptables-based LAN-to-LAN routing helpers
- Residual host route cleanup on tunnel stop

%prep
%setup -q
# Copy ancillary files from SOURCES/ into the build tree
cp %{SOURCE1} .          # pptpconfig.desktop
cp %{SOURCE2} .          # pptpconfig-wrapper.sh (pkexec wrapper)
cp %{SOURCE3} .          # pptpconfig.policy (polkit policy)
cp %{SOURCE4} .          # pptpconfig-modules.conf (kernel module)

%build
# No compilation required — Python application with pkexec wrapper

%install
mkdir -p %{buildroot}%{_bindir}
mkdir -p %{buildroot}%{_libexecdir}
mkdir -p %{buildroot}%{_datadir}/%{name}-ui
mkdir -p %{buildroot}%{_datadir}/pixmaps
mkdir -p %{buildroot}%{_sysconfdir}/%{name}
mkdir -p %{buildroot}%{_datadir}/applications
mkdir -p %{buildroot}%{_datadir}/polkit-1/actions

# Install pkexec wrapper script (Wayland/X11-compatible GUI privilege escalation)
install -m 0755 pptpconfig-wrapper.sh %{buildroot}%{_bindir}/pptpconfig

# Install unprivileged Python script
install -m 0755 pptpconfig.py %{buildroot}%{_libexecdir}/pptpconfig.py

# Install UI file
install -m 0644 pptpconfig.ui %{buildroot}%{_datadir}/%{name}-ui/

# Install pixmaps (icons for the GTK app)
install -m 0644 pixmaps/*.xpm pixmaps/*.png %{buildroot}%{_datadir}/pixmaps/

# Install desktop entry
desktop-file-install \
    --delete-original \
    --dir %{buildroot}%{_datadir}/applications \
    pptpconfig.desktop

# Install polkit policy for pkexec authentication
install -m 0644 pptpconfig.policy \
    %{buildroot}%{_datadir}/polkit-1/actions/org.pptpconfig.policy

# Install kernel module load config
mkdir -p %{buildroot}%{_sysconfdir}/modules-load.d
install -m 0644 pptpconfig-modules.conf \
    %{buildroot}%{_sysconfdir}/modules-load.d/pptpconfig.conf

%post
/usr/bin/update-desktop-database %{_datadir}/applications &>/dev/null || :
# Allow GRE protocol through firewall (required for PPTP tunnels)
if /usr/bin/firewall-cmd --permanent --add-protocol=gre &>/dev/null; then
    /usr/bin/firewall-cmd --reload &>/dev/null || :
fi

%postun
/usr/bin/update-desktop-database %{_datadir}/applications &>/dev/null || :
# Remove GRE rule only when no version of this package is installed.
# During an upgrade the new version was already installed (step 1), so
# this package is still reported by rpm and we keep the GRE rule.
if ! rpm -q pptpconfig-python &>/dev/null; then
    if /usr/bin/firewall-cmd --permanent --remove-protocol=gre &>/dev/null; then
        /usr/bin/firewall-cmd --reload &>/dev/null || :
    fi
fi

%preun
# Remove kernel module from persistent config if present
if [ -f /etc/modules-load.d/pptpconfig.conf ]; then
    /usr/bin/rm -f /etc/modules-load.d/pptpconfig.conf
fi

%files
%doc README DOC-PYTHON-PORT DOC-UPGRADING AUTHORS ChangeLog ChangeLog-legacy LICENSE RELEASE_NOTES
%{_bindir}/pptpconfig
%{_libexecdir}/pptpconfig.py
%{_datadir}/%{name}-ui/pptpconfig.ui
%config(noreplace) %{_sysconfdir}/modules-load.d/pptpconfig.conf
%{_datadir}/applications/pptpconfig.desktop
%{_datadir}/polkit-1/actions/org.pptpconfig.policy
%{_datadir}/pixmaps/add.xpm
%{_datadir}/pixmaps/delete.xpm
%{_datadir}/pixmaps/ping.xpm
%{_datadir}/pixmaps/pptpconfig.png
%{_datadir}/pixmaps/start.xpm
%{_datadir}/pixmaps/stop.xpm
%{_datadir}/pixmaps/update.xpm

%changelog
* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-15
- Make network cells inline-editable in the Edit Network Routes dialog

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-14
- Fix icon-press handler to accept *args (GtkBuilder passes widget + signal args)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-13
- Use GtkEntry secondary-icon-name with icon-press signal for clear button

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-12

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-11
- Use GtkSearchEntry with show_close_icon for built-in clear button

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-10
- Add clear button inside search field (secondary icon position)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-9
- Sort running tunnels first in the list (alphabetical within each group)
- Always show running tunnels in filter results even when search text
  doesn't match their name

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-8
- Fix multi-log-window crash: Close button and title bar X now pass each
  LogWindow's own tunnel name instead of relying on a shared
  current_log_tunnel variable (caused the wrong tunnel's log window to be
  destroyed when multiple tunnels were running)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-7
- Normalise networks config: handle old PHP-format list values as well as
  new dict format (prevents AttributeError on tunnel start)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-6
- Add Obsoletes: php4-pcntl-gtk to auto-remove old PHP-GTK dependency on
  install (verified working: replaced both pptpconfig-20060821 and php4-pcntl-gtk
  on a target system with the old PHP version)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-5
- Use Obsoletes: instead of Conflicts: (auto-removes php4-pcntl-gtk on install)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-4
- Switch from consolehelper/PAM to pkexec/polkit (Wayland-compatible privilege escalation)

* Wed Dec 23 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-3
- Fix PAM config to match working config-util pattern (use include system-auth + pam_timestamp)

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-2
- Remove gtk+ requires line from .ui file (causes CSS assertion failures on newer GTK3)

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.2.0-1
- Add "Force 128-bit Encryption [require-mppe-128]" checkbox to encryption tab and tunnel dialog

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-7
- Restore firewall GRE rule removal in %postun on uninstall

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-6
- Remove pptpconfig-firewalld.service (GRE rule added directly via firewall-cmd in %post)
- Remove pptpconfig-firewalld.service from Makefile SOURCES

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-5
- Add pptpconfig-modules.conf for nf_conntrack_pptp kernel module loading
- Add pptpconfig-firewalld.service to open GRE protocol permanently
- Remove firewall rule cleanup from %postun (keep rule persistent)

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-4
- Fix runtime dependency: pygobject3 → python3-gobject (Fedora provides the latter)

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-3
- Set BuildArch: noarch (pure Python, no compiled code)

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-2
- Switch to consolehelper-gtk for privilege escalation (no custom setuid binary)
- Remove pptpconfig-wrapper.c; use /usr/bin/pptpconfig → consolehelper symlink
- Fix PROGRAM path in pptpconfig.app to /usr/libexec/pptpconfig.py
- Fix UI search paths and pixmaps dir for installed mode

* Tue Dec 22 2026 PPTPConfig Python Port AI-Slop by Rickard Osser <ricky@osser.se> 0.1.0-1
- Initial release: Python GTK3 port of PPTPConfig
- Migrated from PHP-GTK 1 to PyGObject/GTK3
- JSON data format with backward compatibility for PHP-serialized files
- Full feature parity with original PPTPConfig 20060821
- Privilege escalation via consolehelper-gtk (from usermode-gtk)
  - No setuid binary packaged — uses system consolehelper instead
  - PAM service /etc/pam.d/pptpconfig with GTK password dialog
