# Foundation

The founding principles of Evening Star, signed by Justin Chase Ford.

- `FOUNDING.md`: the principles.
- `LINE-0000.txt`: record 0, the first record of the line. It names the founder's keys and who comes after.
- The `.sig` files are the signatures. `FOUNDING.signers` and `MASTER.signers` list the keys that made them.

Check them with OpenSSH:

    ssh-keygen -Y verify -f FOUNDING.signers -I founder -n founding -s FOUNDING.md.sig < FOUNDING.md
    ssh-keygen -Y verify -f FOUNDING.signers -I founder -n founding -s LINE-0000.txt.sig < LINE-0000.txt
    ssh-keygen -Y verify -f MASTER.signers -I master -n founding -s LINE-0000.txt.master.sig < LINE-0000.txt

Each one prints a line starting with `Good "founding" signature`.
