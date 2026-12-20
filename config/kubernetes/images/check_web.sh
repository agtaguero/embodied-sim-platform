export LC_ALL=C
nginx -t -q -e stderr -c /etc/nginx/nginx.conf
cd /usr/share/nginx/html
test -f index.html
test ! -L index.html
test ! -L assets
grep -Fq 'id="root"' index.html
js=0
css=0
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
        *'<script type="module"'*) kind=script; ref=${line#*src=\"} ;;
        *'<link rel="stylesheet"'*) kind=style; ref=${line#*href=\"} ;;
        *'<link rel="modulepreload"'*) kind=preload; ref=${line#*href=\"} ;;
        *) continue ;;
    esac
    ref=${ref%%\"*}
    case "$ref" in /assets/*) file=${ref#/assets/} ;; *) exit 1 ;; esac
    case "$file" in ''|.*|*[!a-zA-Z0-9_.-]*) exit 1 ;; esac
    case "$kind:$file" in
        script:*.js) js=1 ;;
        style:*.css) css=1 ;;
        preload:*.js) ;;
        *) exit 1 ;;
    esac
    test -f "assets/$file"
    test ! -L "assets/$file"
    test -s "assets/$file"
done < index.html
test "$js" = 1
test "$css" = 1
