# Makefile for PPTPConfig Python GTK3 Port
#
# Target packages: tar.gz, RPM
# Install target follows standard FHS conventions.
#
# Usage (run from the python/ directory):
#   make              # Display help info
#   make dist          # Create pptpconfig-python-<VERSION>.tar.gz
#   make rpm           # Build RPM packages (via spec file)
#   make deb           # Convert RPM to .deb (requires alien)
#   make install       # Install application (requires root)
#   make clean         # Remove build artifacts
#   make distclean     # Remove all generated files
#   make package       # Build both tar.gz and RPM

PYTHON        = python3
VERSION       = 0.9.0
RELEASE       = 6
PACKAGE       = pptpconfig-python

sbindir       = /usr/bin
libexecdir    = /usr/libexec
sysconfdir    = /etc
datadir       = /usr/share

INSTALL       = install
RM            = rm -f
MV            = mv
MKDIR         = mkdir -p
CP            = cp
TAR           = tar
SHA256SUM     = sha256sum
RPMBUILD      = rpmbuild

# Source files (relative to this Makefile's location: python/)
PYSCRIPT      = pptpconfig.py
UIFILE        = pptpconfig.ui

# Directories
PIXMAPDIR     = pixmaps

all:
	@echo "PPTPConfig Python GTK3 Port v$(VERSION)"
	@echo ""
	@echo "Available targets:"
	@echo "  make dist      - Create source tarball"
	@echo "  make rpm       - Build RPM packages"
	@echo "  make deb       - Convert RPM to .deb"
	@echo "  make install   - Install application (requires root)"
	@echo "  make clean     - Remove build artifacts"
	@echo "  make package   - Build tar.gz and RPM"
	@echo ""
	@echo "Install locations:"
	@echo "  Script:    $(libexecdir)/pptpconfig.py"
	@echo "  Wrapper:   $(sbindir)/pptpconfig -> pkexec (polkit auth)"
	@echo "  Policy:    /usr/share/polkit-1/actions/org.pptpconfig.policy"
	@echo "  UI file:   $(datadir)/$(PACKAGE)-ui/$(UIFILE)"
	@echo "  Icons:     $(datadir)/pixmaps/"

distclean: clean
	-$(RM) -r dist/ $(PACKAGE)-$(VERSION)*.tar.gz

# ─── Source Distribution ─────────────────────────────────────
dist: distclean
	$(MKDIR) $(PACKAGE)-$(VERSION)
	$(CP) $(PYSCRIPT)                     $(PACKAGE)-$(VERSION)/
	$(CP) $(UIFILE)                       $(PACKAGE)-$(VERSION)/
	$(MKDIR) $(PACKAGE)-$(VERSION)/pixmaps
	$(CP) $(PIXMAPDIR)/*.xpm $(PIXMAPDIR)/*.png           $(PACKAGE)-$(VERSION)/pixmaps/
	$(CP) pptpconfig-wrapper.sh           $(PACKAGE)-$(VERSION)/
	$(CP) pptpconfig.policy               $(PACKAGE)-$(VERSION)/
	$(CP) docs/DOC-PYTHON-PORT           $(PACKAGE)-$(VERSION)/
	$(CP) docs/DOC-UPGRADING             $(PACKAGE)-$(VERSION)/
	$(CP) README                         $(PACKAGE)-$(VERSION)/
	$(CP) docs/ChangeLog                 $(PACKAGE)-$(VERSION)/
	$(CP) docs/ChangeLog-legacy          $(PACKAGE)-$(VERSION)/
	$(CP) docs/AUTHORS                   $(PACKAGE)-$(VERSION)/
	$(CP) docs/LICENSE                   $(PACKAGE)-$(VERSION)/
	$(CP) docs/RELEASE_NOTES             $(PACKAGE)-$(VERSION)/
	$(MKDIR) dist
	$(TAR) czf dist/$(PACKAGE)-$(VERSION).tar.gz $(PACKAGE)-$(VERSION)
	$(RM) -r $(PACKAGE)-$(VERSION)
	$(SHA256SUM) dist/$(PACKAGE)-$(VERSION).tar.gz

# ─── Install ─────────────────────────────────────────────────
install:
	$(MKDIR) -p $(DESTDIR)$(sbindir)
	$(MKDIR) -p $(DESTDIR)$(libexecdir)
	$(MKDIR) -p $(DESTDIR)$(sysconfdir)/pptpconfig
	$(MKDIR) -p $(DESTDIR)$(datadir)/applications
	$(MKDIR) -p $(DESTDIR)$(datadir)/$(PACKAGE)-ui
	$(MKDIR) -p $(DESTDIR)$(datadir)/pixmaps

	# pkexec wrapper script (Wayland/X11-compatible GUI privilege escalation)
	$(INSTALL) -m 755 pptpconfig-wrapper.sh $(DESTDIR)$(sbindir)/pptpconfig

	# Unprivileged Python script (exec'd by pkexec as root after polkit auth)
	$(INSTALL) -m 755 $(PYSCRIPT)         $(DESTDIR)$(libexecdir)/pptpconfig.py

	$(INSTALL) -m 644 $(UIFILE)           $(DESTDIR)$(datadir)/$(PACKAGE)-ui/
	$(INSTALL) -m 644 $(PIXMAPDIR)/*.xpm  $(DESTDIR)$(datadir)/pixmaps/
	$(INSTALL) -m 644 pptpconfig.desktop  \
		$(DESTDIR)$(datadir)/applications/PPTP-$(PACKAGE).desktop

	# Polkit policy for pkexec authentication
	$(INSTALL) -m 644 pptpconfig.policy \
		$(DESTDIR)$(datadir)/polkit-1/actions/

	@echo "Installed to $(DESTDIR)"

# ─── RPM Packaging ───────────────────────────────────────────
RPM_SOURCES   = /usr/src/rpm/SOURCES

rpm: dist
	$(MKDIR) -p /tmp/$(PACKAGE)-rpm-build/SPECS /tmp/$(PACKAGE)-rpm-build/SOURCES
	$(CP) dist/$(PACKAGE)-$(VERSION).tar.gz /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) $(PIXMAPDIR)/*.xpm $(PIXMAPDIR)/*.png     /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) pptpconfig.desktop              /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) pptpconfig-wrapper.sh           /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) pptpconfig.policy               /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) pptpconfig-modules.conf         /tmp/$(PACKAGE)-rpm-build/SOURCES/
	$(CP) docs/LICENSE                    /tmp/$(PACKAGE)-rpm-build/SOURCES/
	sed \
		-e 's/@VERSION@/$(VERSION)/g' \
		-e 's/@RELEASE@/$(RELEASE)/g' \
		-e 's/@PACKAGE@/$(PACKAGE)/g' \
		-e 's|@RPMBUILD@|$(RPMBUILD)|g' \
		spec/pptpconfig-python.spec > /tmp/$(PACKAGE)-rpm-build/SPECS/$(PACKAGE).spec
	$(RPMBUILD) -ba \
		--define "_topdir /tmp/$(PACKAGE)-rpm-build" \
		--define "_build_id_macros 0" \
		--define "debug_package %{nil}" \
		/tmp/$(PACKAGE)-rpm-build/SPECS/$(PACKAGE).spec
	@echo ""
	@echo "RPM build complete."
	@echo "Noarch RPM: /tmp/$(PACKAGE)-rpm-build/RPMS/noarch/"
	@echo "Source RPM: /tmp/$(PACKAGE)-rpm-build/SRPMS/"

# ─── Debian Packaging (via alien) ────────────────────────────
deb: rpm
	@if command -v alien >/dev/null 2>&1; then \
		ALIEN_RPM=$$(ls /tmp/$(PACKAGE)-rpm-build/RPMS/noarch/$(PACKAGE)-*.rpm 2>/dev/null | head -1); \
		if [ -n "$$ALIEN_RPM" ]; then \
			alien --to-deb "$$ALIEN_RPM"; \
			$(MV) $(PACKAGE)_$(VERSION)*.deb dist/; \
		else \
			echo "No RPM found to convert."; \
		fi; \
	else \
		echo "alien not found. Install it to build .deb packages."; \
	fi

# ─── Package targets ─────────────────────────────────────────
package: rpm

# ─── Clean ───────────────────────────────────────────────────
clean:
	-$(RM) -r /tmp/$(PACKAGE)-rpm-build dist/*.tar.gz

.PHONY: all distclean dist install rpm deb package clean
