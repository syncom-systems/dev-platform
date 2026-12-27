import Native.Use

#guard Native.twice 4 = 8

#eval show IO Unit from IO.println s!"twice 4 = {Native.twice 4}, thrice 4 = {Native.thrice 4}"
