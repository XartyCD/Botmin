Сборка

# 1) Обнови .spec в rpmbuild
cp frontend/packaging/rpm/python3-darkdetect.spec    ~/.rpmbuild/SPECS/
cp frontend/packaging/rpm/python3-customtkinter.spec ~/.rpmbuild/SPECS/
cp frontend/packaging/rpm/botmin-desktop.spec        ~/.rpmbuild/SPECS/

# 2) Собери новый tar.gz с фронтом и спеками
tar -czf ~/.rpmbuild/SOURCES/botmin-desktop-0.1.0.tar.gz \
    --transform='s,^,botmin-desktop-0.1.0/,' \
    frontend frontend/packaging

# 3) (Если архивов ещё нет) забери исходники зависимостей
curl -L https://files.pythonhosted.org/packages/source/d/darkdetect/darkdetect-0.8.0.tar.gz \
     -o ~/.rpmbuild/SOURCES/darkdetect-0.8.0.tar.gz
curl -L https://files.pythonhosted.org/packages/source/c/customtkinter/customtkinter-5.2.2.tar.gz \
     -o ~/.rpmbuild/SOURCES/customtkinter-5.2.2.tar.gz

# 4) Собери rpm-зависимости и сам клиент
rpmbuild -bb ~/.rpmbuild/SPECS/python3-darkdetect.spec
rpmbuild -bb ~/.rpmbuild/SPECS/python3-customtkinter.spec
rpmbuild -bb ~/.rpmbuild/SPECS/botmin-desktop.spec


Установка
sudo dnf install \
  ~/.rpmbuild/RPMS/noarch/python3-darkdetect-0.8.0-1*.rpm \
  ~/.rpmbuild/RPMS/noarch/python3-customtkinter-5.2.2-1*.rpm \
  ~/.rpmbuild/RPMS/noarch/botmin-desktop-0.1.0-1*.rpm
