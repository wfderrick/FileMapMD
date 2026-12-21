# Fix postgres.py - remove duplicate code
with open('d:/Github Repositories/custom-database/postgres.py', 'r') as f:
    lines = f.readlines()

print(f'Total lines: {len(lines)}')

# Find the first occurrence of 'def _index_file'
index_file_line = None
for i, line in enumerate(lines):
    if 'def _index_file' in line:
        index_file_line = i
        break

print(f'Found _index_file at line {index_file_line + 1}')

# Find the end of the _index_file method (last line with 'return {"status": "ok"}')
end_line = None
for i in range(len(lines) - 1, -1, -1):
    if 'return {"status": "ok"}' in lines[i]:
        end_line = i + 1
        break

print(f'Found status ok at line {end_line}')

# Keep only up to the end of _index_file method
if end_line:
    lines = lines[:end_line]
    print(f'New file length: {len(lines)}')
    
    # Write the cleaned file
    with open('d:/Github Repositories/custom-database/postgres.py', 'w') as f:
        f.writelines(lines)
    
    print('File cleaned successfully')
else:
    print('Could not find end of _index_file method')
